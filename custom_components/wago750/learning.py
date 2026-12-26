"""Learn how long shutters take, from the current of their motor.

The end switch cuts off the motor at both ends. The sensor may also measure other devices,
such as the whole house: the motor is the longest time with a higher current. Devices that
switch on for some seconds only disturb a single drive, so every direction is measured until
two drives agree.
"""

import asyncio
from collections import deque
from collections.abc import Callable
import contextlib
from datetime import timedelta
from itertools import pairwise
import logging
from statistics import median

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
QUIET_TIME = 12.0
# Until then even a slow sensor shows the motor
START_TIMEOUT = 8.0
# So long the current has to stay low at the end
END_TIME = 4.0
# Whatever is shorter is another device
SHORTEST_TRAVEL = 6.0
# Values from which the median is taken, against single wrong ones
SMOOTHING = 5
# Part of the quiet time without other devices
QUIET_SHARE = 0.6

MIN_RUNS = 2
MAX_RUNS = 4
# Two drives may differ by this share, but at least by this many seconds
TOLERANCE_SHARE = 0.05
TOLERANCE = 1.0
# Slow sensors add the time between two of their values, up to this limit
MAX_REPORT_TIME = 2.5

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


class _NoEndError(LearningError):
    """The current has not dropped again."""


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


class Detector:
    """Finds the motor in the current during one drive."""

    def __init__(self, quiet: list[float], smallest_step: float) -> None:
        """Use the lower values before the drive, as another device may have been on."""
        lower = sorted(quiet)[: max(round(len(quiet) * QUIET_SHARE), 1)]
        self._base = median(lower)
        noise = max(abs(value - self._base) for value in lower)
        self._smallest = max(3 * noise, smallest_step)
        self._raw: deque[float] = deque(maxlen=SMOOTHING)
        self._samples: list[tuple[float, float]] = []

    def add(self, time: float, value: float) -> bool:
        """Add a value with the time since the start; True if the drive is over."""
        self._raw.append(value)
        self._samples.append((time, median(self._raw)))
        if time < START_TIMEOUT:
            return False
        limit = self._limit()
        for earlier, smoothed in reversed(self._samples):
            if smoothed > limit:
                return False
            if time - earlier >= END_TIME:
                return True
        return False

    def _limit(self) -> float:
        """Return the current between a standing and a running motor."""
        limit = self._base + self._smallest
        if high := [value for _, value in self._samples if value > limit]:
            limit = max(limit, (self._base + median(high)) / 2)
        return limit

    @property
    def seconds(self) -> float | None:
        """Longest time with a higher current, None if no motor was running."""
        limit = self._limit()
        longest = 0.0
        begin: float | None = None
        for time, value in self._samples:
            if value <= limit:
                begin = None
                continue
            if begin is None:
                begin = time
            longest = max(longest, time - begin)
        return longest if longest >= SHORTEST_TRAVEL else None


def agreeing(values: list[float], extra: float = 0) -> float | None:
    """Return the mean of the two closest times, None if they differ too much."""
    if len(values) < 2:
        return None
    ordered = sorted(values)
    first, second = min(pairwise(ordered), key=lambda pair: pair[1] - pair[0])
    result = (first + second) / 2
    if second - first > max(TOLERANCE, TOLERANCE_SHARE * result) + extra:
        return None
    return result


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
        self._sensor = sensor
        self._hass = hass
        # Times of the last values, to see how often the sensor reports
        self._reports: list[float] = []

    def _report_time(self) -> float:
        """Return the usual time between two values of the sensor."""
        gaps = [later - earlier for earlier, later in pairwise(self._reports)]
        return min(median(gaps), MAX_REPORT_TIME) if gaps else 0

    async def _next(self) -> tuple[float, float]:
        """Wait for the next value and return it with its time."""
        await asyncio.sleep(SAMPLE_INTERVAL)
        if self._shutter.command != self._command:
            raise AbortedError("aborted")
        if (value := self._sample()) is None:
            raise LearningError("no_value")
        if (state := self._hass.states.get(self._sensor)) and (
            not self._reports or state.last_reported_timestamp != self._reports[-1]
        ):
            self._reports.append(state.last_reported_timestamp)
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
        detector = Detector(await self._collect(QUIET_TIME), self._smallest_step)
        self._command = await self._shutter.async_drive(direction)
        started = self._loop.time()
        while True:
            time, value = await self._next()
            if detector.add(time - started, value):
                break
            if time - started > MAX_TRAVEL - 1:
                await self._stop()
                raise _NoEndError("no_end")
        await self._stop()
        return detector.seconds

    async def _finish(self, direction: int) -> None:
        """Drive to the end without measuring."""
        self._command = await self._shutter.async_drive(direction)
        await self._collect(MAX_TRAVEL - 1)
        await self._stop()

    async def measure(self) -> dict[str, float]:
        """Return the times of both directions."""
        # At the upper end already, the motor does not start
        with contextlib.suppress(_NoEndError):
            await self.run(UP)
        times: dict[int, list[float]] = {UP: [], DOWN: []}
        for count in range(1, MAX_RUNS + 1):
            problem = "no_current"
            for direction in (DOWN, UP):
                try:
                    seconds = await self.run(direction)
                except _NoEndError:
                    problem = "no_end"
                    continue
                if seconds is None:
                    # Another device may have hidden the motor, so go on to the end
                    await self._finish(direction)
                else:
                    times[direction].append(seconds)
            if not times[UP] and not times[DOWN]:
                raise LearningError(problem)
            if count < MIN_RUNS:
                continue
            extra = self._report_time()
            up, down = (agreeing(times[way], extra) for way in (UP, DOWN))
            if up is not None and down is not None:
                return {CONF_UP_TIME: round(up, 1), CONF_DOWN_TIME: round(down, 1)}
        raise LearningError("unclear")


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
