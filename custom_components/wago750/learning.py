"""Learn how long shutters take, from the current of their motor.

The end switch cuts off the motor at both ends. The sensor may also measure other devices,
such as the whole house: only the step of the current when the motor starts and stops counts.
Every direction is measured twice, and the times are only used if both agree.
"""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
from statistics import mean, median

from wg750xxx.core import ModbusError

from homeassistant.const import STATE_HOME, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import CONF_AUTO_LEARN, CONF_FROM, CONF_PERSONS, CONF_TO, DOMAIN
from .hub import WagoConfigEntry
from .readings import convert, find_reading
from .shutters import (
    CONF_DOWN_TIME,
    CONF_UP,
    CONF_UP_TIME,
    DOWN,
    MAX_TRAVEL,
    OPEN,
    TO_LEARN,
    UP,
    Shutter,
    ShutterLockedError,
    shutters_of,
)

_LOGGER = logging.getLogger(__name__)

# Seconds
SAMPLE_INTERVAL = 0.1
QUIET_TIME = 3.0
START_TIMEOUT = 5.0
# The level is measured after the high current at the start
SETTLE_TIME = 1.0
LEVEL_TIME = 1.0
# So long the current has to stay low at the end
END_TIME = 1.0
SHORTEST_TRAVEL = 3.0

RUNS = 2
# Both runs may differ by this share, but at least by this many seconds
TOLERANCE_SHARE = 0.05
TOLERANCE = 1.0

# Smallest step that can be a motor
SMALLEST_STEP = {"A": 0.15, "mA": 150, "W": 30, "kW": 0.03}

AUTO_CHECK = timedelta(minutes=5)
AUTO_INTERVAL = timedelta(days=30)
AUTO_RETRY = timedelta(days=1)

type Sampler = Callable[[], float | None]

# Only one shutter at a time, as they may share a sensor
_QUEUE: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_learning")


class LearningError(Exception):
    """The times could not be measured; the text is the key of the reason."""


class AbortedError(LearningError):
    """Someone has used the shutter meanwhile."""


def create_sampler(hass: HomeAssistant, entity_id: str) -> Sampler:
    """Return a function for the current value of a sensor.

    Readings of a WAGO coupler are taken from the last poll, which is much more often than
    their entity shows them.
    """
    registered = er.async_get(hass).async_get(entity_id)
    if registered and registered.platform == DOMAIN and registered.config_entry_id:
        entry: WagoConfigEntry | None = hass.config_entries.async_get_entry(
            registered.config_entry_id
        )
        hub = getattr(entry, "runtime_data", None)
        for module in hub.modules if entry and hub else ():
            for channel in module.channels:
                reading = find_reading(entry, module, channel)
                if reading and registered.unique_id.endswith(reading.subentry_id):
                    data = dict(reading.data)
                    return lambda: (
                        convert(channel.value, data) if hub.available else None
                    )

    def sample() -> float | None:
        state = hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        try:
            return float(state.state)
        except ValueError:
            return None

    return sample


class _Measurement:
    """Measures the drives of one shutter."""

    def __init__(self, hass: HomeAssistant, shutter: Shutter, sensor: str) -> None:
        """Prepare the measurement."""
        self._loop = hass.loop
        self._shutter = shutter
        self._sample = create_sampler(hass, sensor)
        state = hass.states.get(sensor)
        unit = state.attributes.get("unit_of_measurement") if state else None
        self._smallest_step = SMALLEST_STEP.get(unit or "A", 0.15)
        self._command = shutter.command

    async def _next(self) -> tuple[float, float]:
        """Wait for the next value and return it with its time."""
        await asyncio.sleep(SAMPLE_INTERVAL)
        if self._shutter.command != self._command:
            raise AbortedError("aborted")
        if (value := self._sample()) is None:
            raise LearningError("no_value")
        return self._loop.time(), value

    async def _collect(self, seconds: float) -> list[float]:
        """Return all values of a period."""
        end = self._loop.time() + seconds
        values = []
        while self._loop.time() < end or not values:
            values.append((await self._next())[1])
        return values

    async def _stop(self) -> None:
        """Stop the shutter."""
        await self._shutter.async_stop()
        self._command = self._shutter.command

    async def run(self, direction: int) -> float | None:
        """Drive to an end and return the seconds, None if the motor did not start."""
        quiet = await self._collect(QUIET_TIME)
        base = median(quiet)
        noise = max(abs(value - base) for value in quiet)
        smallest = max(4 * noise, self._smallest_step)
        self._command = await self._shutter.async_drive(direction)
        started = self._loop.time()

        # Skip single values, which may be a disturbance
        samples: list[tuple[float, float]] = []
        rise: float | None = None
        while rise is None:
            samples.append(await self._next())
            if all(value > base + smallest for _, value in samples[-2:]) and (
                len(samples) > 1
            ):
                rise = samples[-2][0]
            elif samples[-1][0] - started > START_TIMEOUT:
                await self._stop()
                return None
        while samples[-1][0] < rise + SETTLE_TIME + LEVEL_TIME:
            samples.append(await self._next())
        level = median(value for time, value in samples if time >= rise + SETTLE_TIME)
        half = base + (level - base) / 2
        if level - base < smallest:
            raise LearningError("unclear")
        begin = next(time for time, value in samples if value > half)

        low_since: float | None = None
        while low_since is None or samples[-1][0] - low_since < END_TIME:
            samples.append(await self._next())
            time, value = samples[-1]
            if value > half:
                low_since = None
            elif low_since is None:
                low_since = time
            if time - started > MAX_TRAVEL - 1:
                raise LearningError("no_end")
        await self._stop()
        if low_since - begin < SHORTEST_TRAVEL:
            raise LearningError("unclear")
        return low_since - begin

    async def measure(self) -> dict[str, float]:
        """Return the times of both directions."""
        # At the upper end already, the motor does not start
        await self.run(UP)
        times: dict[int, list[float]] = {UP: [], DOWN: []}
        for _ in range(RUNS):
            for direction in (DOWN, UP):
                if (seconds := await self.run(direction)) is None:
                    raise LearningError("no_current")
                times[direction].append(seconds)
        for values in times.values():
            allowed = max(TOLERANCE, TOLERANCE_SHARE * mean(values))
            if max(values) - min(values) > allowed:
                raise LearningError("unclear")
        return {
            CONF_UP_TIME: round(mean(times[UP]), 1),
            CONF_DOWN_TIME: round(mean(times[DOWN]), 1),
        }


async def async_learn(
    hass: HomeAssistant, entry: WagoConfigEntry, shutter: Shutter
) -> bool:
    """Measure the times of a shutter, store them and return to the old position."""
    if shutter.learning or (sensor := shutter.current_sensor) is None:
        return False
    name = shutter.subentry.title
    issue_id = f"learning_failed_{shutter.subentry.subentry_id}"
    shutter.set_learning(True)
    try:
        async with hass.data.setdefault(_QUEUE, asyncio.Lock()):
            if shutter.locked:
                raise LearningError("locked")
            position = shutter.position
            measurement = _Measurement(hass, shutter, sensor)
            try:
                times = await measurement.measure()
            except AbortedError:
                raise
            except ShutterLockedError as e:
                raise LearningError("locked") from e
            except LearningError:
                await shutter.async_stop()
                raise
            subentry = entry.subentries[shutter.subentry.subentry_id]
            hass.config_entries.async_update_subentry(
                entry, subentry, data={**subentry.data, **times}
            )
            shutter.set_subentry(entry.subentries[subentry.subentry_id])
            shutter.set_learned()
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            _LOGGER.info("%s has learned its times: %s", name, times)
            if position is not None and position < OPEN:
                await shutter.async_move(position)
    except AbortedError:
        _LOGGER.info("Learning the times of %s was aborted", name)
        return False
    except ShutterLockedError:
        return True  # stays up
    except (LearningError, ModbusError) as e:
        reason = str(e) if isinstance(e, LearningError) else "connection"
        _LOGGER.warning("%s could not learn its times: %s", name, e)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"learning_{reason}",
            translation_placeholders={"name": name},
        )
        return False
    else:
        return True
    finally:
        shutter.set_learning(False)


@callback
def async_start_learning(
    hass: HomeAssistant, entry: WagoConfigEntry, shutter: Shutter
) -> None:
    """Learn in the background, as it takes some minutes."""
    entry.async_create_background_task(
        hass, async_learn(hass, entry, shutter), f"{DOMAIN} learn"
    )


@callback
def async_setup_learning(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Start with new shutters and learn from time to time, if this is allowed."""
    waiting = hass.data.get(TO_LEARN, set())
    for shutter in shutters_of(hass, entry).values():
        key = (entry.entry_id, shutter.subentry.data[CONF_UP])
        if key in waiting:
            waiting.discard(key)
            async_start_learning(hass, entry, shutter)

    if not entry.options.get(CONF_AUTO_LEARN):
        return
    attempts: dict[str, float] = {}
    busy = False

    async def check(_: object) -> None:
        nonlocal busy
        if busy:
            return
        busy = True
        try:
            for key, shutter in list(shutters_of(hass, entry).items()):
                now = hass.loop.time()
                recently = now - attempts.get(key, float("-inf"))
                if (
                    is_good_time(hass, entry)
                    and is_due(shutter)
                    and recently >= AUTO_RETRY.total_seconds()
                ):
                    attempts[key] = now
                    await async_learn(hass, entry, shutter)
        finally:
            busy = False

    entry.async_on_unload(async_track_time_interval(hass, check, AUTO_CHECK))


def is_due(shutter: Shutter) -> bool:
    """Whether the times should be measured again."""
    return (
        shutter.current_sensor is not None
        and not shutter.locked
        and not shutter.direction
        and (
            shutter.learned is None
            or dt_util.utcnow() - shutter.learned > AUTO_INTERVAL
        )
    )


def is_good_time(hass: HomeAssistant, entry: WagoConfigEntry) -> bool:
    """Whether it is the right time of the day and nobody is at home."""
    start, end = (
        dt_util.parse_time(entry.options[key]) for key in (CONF_FROM, CONF_TO)
    )
    if start is None or end is None or not start <= dt_util.now().time() < end:
        return False
    persons = [hass.states.get(person) for person in entry.options[CONF_PERSONS]]
    return bool(persons) and all(
        person is not None
        and person.state not in (STATE_HOME, STATE_UNKNOWN, STATE_UNAVAILABLE)
        for person in persons
    )
