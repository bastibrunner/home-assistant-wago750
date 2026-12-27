"""Shutters: a motor with one relay for each direction and end switches.

The position is calculated from the time the relays are on. This also follows other
programs that switch the same relays.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
import logging
from typing import Any

import probatio
from wg750xxx.core import Channel, DigitalOutput, ModbusError, Module

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME, STATE_OFF
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, SUBENTRY_SHUTTER
from .entity import channels_of
from .hub import WagoConfigEntry, input_key

_LOGGER = logging.getLogger(__name__)

CONF_CONTACT = "contact"
CONF_CURRENT = "current_sensor"
CONF_DOWN = "down"
CONF_DOWN_TIME = "down_time"
CONF_LEARN = "learn"
CONF_MODULE = "module"
CONF_UP = "up"
CONF_UP_TIME = "up_time"
TIMES = (CONF_UP_TIME, CONF_DOWN_TIME)

UP, DOWN = 1, -1
OPEN, CLOSED = 100, 0

# Seconds without power before the motor turns the other way
REVERSE_PAUSE = 0.5
# Longest time of a shutter, also used while its own time is not known
MAX_TRAVEL = 90.0
# A drive to an end takes longer than calculated, so that the end switch is reached
OVERRUN_SHARE = 0.1
OVERRUN = 1.0
# Seconds until switching off is tried again after an error
RETRY_DELAY = 1.0
# Seconds between two reports of the position
REPORT_INTERVAL = 1.0


class ShutterLockedError(Exception):
    """The contact is open, so the shutter must not go down."""


class PositionUnknownError(Exception):
    """A position between the ends needs the times of the shutter."""


@dataclass
class ShutterData:
    """Shutters of a config entry and what is remembered about them."""

    store: Store[dict[str, Any]]
    shutters: dict[str, "Shutter"] = field(default_factory=dict)

    def save(self) -> None:
        """Store everything soon."""
        self.store.async_delay_save(self.as_dict, 0)

    def as_dict(self) -> dict[str, Any]:
        """Return what is stored."""
        return {key: item.as_dict() for key, item in self.shutters.items()}


SHUTTERS: HassKey[dict[str, ShutterData]] = HassKey(f"{DOMAIN}_shutters")
# Relays of new shutters that have to learn their times after the reload
TO_LEARN: HassKey[set[tuple[str, str]]] = HassKey(f"{DOMAIN}_to_learn")


def shutters_of(hass: HomeAssistant, entry: WagoConfigEntry) -> dict[str, "Shutter"]:
    """Return the shutters of a config entry by the id of their subentry."""
    data = hass.data.get(SHUTTERS, {}).get(entry.entry_id)
    return data.shutters if data else {}


def find_shutter(
    entry: WagoConfigEntry, module: Module, channel: Channel
) -> ConfigSubentry | None:
    """Return the shutter an output belongs to."""
    key = input_key(module, channel)
    for subentry in entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_SHUTTER and key in (
            subentry.data[CONF_UP],
            subentry.data[CONF_DOWN],
        ):
            return subentry
    return None


def _store(hass: HomeAssistant, entry: WagoConfigEntry) -> Store[dict[str, Any]]:
    """Return the file with the positions."""
    return Store(hass, 1, f"{DOMAIN}.shutters.{entry.entry_id}")


async def async_create_shutters(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Create all shutters with their last positions."""
    data = ShutterData(_store(hass, entry))
    stored = await data.store.async_load() or {}
    outputs = {
        input_key(module, channel): channel
        for module, channel in channels_of(entry.runtime_data, DigitalOutput)
    }
    for key, subentry in entry.subentries.items():
        if subentry.subentry_type != SUBENTRY_SHUTTER:
            continue
        up, down = (outputs.get(subentry.data[relay]) for relay in (CONF_UP, CONF_DOWN))
        if up is not None and down is not None:
            data.shutters[key] = Shutter(
                hass, subentry, up, down, stored.get(key, {}), data.save
            )
    hass.data.setdefault(SHUTTERS, {})[entry.entry_id] = data
    for shutter in data.shutters.values():
        await shutter.async_start()


async def async_close_shutters(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Stop all shutters that were started here. The hub must still be running."""
    if data := hass.data.get(SHUTTERS, {}).pop(entry.entry_id, None):
        for shutter in data.shutters.values():
            await shutter.async_close()
        await data.store.async_save(data.as_dict())


async def async_forget_shutters(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Delete the stored positions."""
    await _store(hass, entry).async_remove()


class Shutter:
    """Drives a shutter. Both relays are never on at the same time."""

    def __init__(
        self,
        hass: HomeAssistant,
        subentry: ConfigSubentry,
        up: DigitalOutput,
        down: DigitalOutput,
        stored: dict[str, Any],
        save: Callable[[], None],
    ) -> None:
        """Create the shutter; nothing is switched."""
        self.subentry = subentry
        self.learned: datetime | None = dt_util.parse_datetime(
            stored.get("learned") or ""
        )
        # True while the times are measured or the shutter waits for this
        self.learning = False
        # Changes with every command, so that older ones can tell that they are outdated
        self.command = 0
        self.last_direction: int = stored.get("last_direction", UP)
        self._hass = hass
        self._up = up
        self._down = down
        self._save = save
        self._loop = hass.loop
        self._lock = asyncio.Lock()
        # Position at the last start or stop, None if it is not known
        self._position: float | None = stored.get("position")
        self._direction = 0
        self._since = 0.0
        self._stopped: tuple[int, float] = (0, 0.0)
        # Whether the shutter was started here and not by another program
        self._driving: bool = stored.get("driving", False)
        self._switching = False
        # After an error a relay may be on although its last known state is off
        self._unsure = False
        self._ignore_contact = False
        self._timer: asyncio.TimerHandle | None = None
        self._report_timer: asyncio.TimerHandle | None = None
        self._subscribers: list[Callable[[], None]] = []
        self._unsubscribe: list[Callable[[], None]] = []

    @property
    def direction(self) -> int:
        """Direction in which the shutter moves, 0 if it does not."""
        return self._direction

    @property
    def position(self) -> float | None:
        """Position from 0 (closed) to 100 (open), None if it is not known."""
        if self._position is None or not self._direction:
            return self._position
        if (travel := self.travel_time(self._direction)) is None:
            return None
        moved = (self._loop.time() - self._since) / travel * OPEN * self._direction
        return min(max(self._position + moved, CLOSED), OPEN)

    @property
    def current_sensor(self) -> str | None:
        """Entity that measures the current of the motor."""
        return self.subentry.data.get(CONF_CURRENT)

    @property
    def has_times(self) -> bool:
        """Whether positions between the ends are possible."""
        return all(self.subentry.data.get(key) for key in TIMES)

    @property
    def locked(self) -> bool:
        """Whether the contact forbids to go down. Without a known state it does."""
        if not (contact := self.subentry.data.get(CONF_CONTACT)):
            return False
        state = self._hass.states.get(contact)
        return state is None or state.state != STATE_OFF

    def travel_time(self, direction: int) -> float | None:
        """Return the seconds from one end to the other."""
        key = CONF_UP_TIME if direction == UP else CONF_DOWN_TIME
        return self.subentry.data.get(key) or None

    def as_dict(self) -> dict[str, Any]:
        """Return what has to survive a restart. A moving shutter has no known position."""
        return {
            "position": None if self._direction else self._position,
            "driving": self._driving,
            "last_direction": self.last_direction,
            "learned": self.learned.isoformat() if self.learned else None,
        }

    def set_learned(self) -> None:
        """Remember when the times were measured. This always ends at the upper end."""
        self.learned = dt_util.utcnow()
        self._position = OPEN
        self._save()

    def set_subentry(self, subentry: ConfigSubentry) -> None:
        """Use changed times from now on."""
        if subentry.data != self.subentry.data:
            # Keep what was calculated with the old ones
            position = self.position
            self.subentry = subentry
            self._position, self._since = position, self._loop.time()
        self._report()

    def set_learning(self, learning: bool) -> None:
        """Show whether the times are being measured."""
        self.learning = learning
        self._report()

    def subscribe(self, func: Callable[[], None]) -> Callable[[], None]:
        """Call the function after changes; returns a function that ends this."""
        self._subscribers.append(func)
        return lambda: self._subscribers.remove(func)

    async def async_start(self) -> None:
        """Follow the relays, and switch off what a crash has left on."""
        self._unsubscribe = [
            self._up.subscribe(self._relay_changed),
            self._down.subscribe(self._relay_changed),
        ]
        if contact := self.subentry.data.get(CONF_CONTACT):
            self._unsubscribe.append(
                async_track_state_change_event(
                    self._hass, contact, self._contact_changed
                )
            )
        was_driving, self._driving = self._driving, False
        self._relay_changed()
        if was_driving and (self._up.value or self._down.value):
            try:
                await self.async_stop()
            except ModbusError as e:
                _LOGGER.warning("%s was not stopped: %s", self.subentry.title, e)

    async def async_close(self) -> None:
        """End everything and stop the shutter if it was started here."""
        self.command += 1
        self._cancel_timer()
        async with self._lock:
            if self._driving or self._unsure:
                try:
                    await self._switch_off()
                except (ModbusError, RuntimeError) as e:
                    _LOGGER.warning("%s was not stopped: %s", self.subentry.title, e)
        self._cancel_timer()
        if self._report_timer is not None:
            self._report_timer.cancel()
            self._report_timer = None
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []

    async def async_move(self, target: float, *, ignore_contact: bool = False) -> None:
        """Start to drive to a position. Drives to an end are always long enough to get there."""
        position = self.position
        if CLOSED < target < OPEN and not self.has_times:
            raise PositionUnknownError
        goes_down = target == CLOSED or (
            target < OPEN if position is None else target < position
        )
        if goes_down and not ignore_contact and self.locked:
            raise ShutterLockedError
        self.command += 1
        command = self.command
        async with self._lock:
            if command != self.command:
                return
            self._ignore_contact = ignore_contact
            await self._drive_to(target)

    async def async_stop(self) -> None:
        """Stop, no matter who has started the shutter."""
        self.command += 1
        self._cancel_timer()
        async with self._lock:
            await self._switch_off()

    async def async_drive(self, direction: int) -> int:
        """Drive without a target to measure the time; returns the number of the command.

        It ends with the next command, at the latest after the longest time.
        """
        self.command += 1
        command = self.command
        async with self._lock:
            self._ignore_contact = False
            if await self._switch_on(direction):
                self._finish_in(MAX_TRAVEL)
        return command

    async def _drive_to(self, target: float) -> None:
        """Switch the relays and the timer. The lock must be held."""
        then = None
        start = self.position
        if target in (OPEN, CLOSED):
            direction = UP if target == OPEN else DOWN
        elif start is None:
            # The upper end tells the position; from there it goes on to the target
            direction, then, target = UP, target, OPEN
        elif abs(target - start) < 0.5:
            await self._switch_off()
            return
        else:
            direction = UP if target > start else DOWN
        if not await self._switch_on(direction):
            return
        travel = self.travel_time(direction)
        position = None if start == target else self.position
        if travel is None or position is None:
            # Without a position, or to correct a wrong one
            seconds = self._full_time(direction)
        else:
            seconds = abs(target - position) / OPEN * travel
            if target in (OPEN, CLOSED):
                seconds += travel * OVERRUN_SHARE + OVERRUN
        self._finish_in(seconds, then)

    def _full_time(self, direction: int) -> float:
        """Return the seconds after which the shutter is at the end for sure."""
        if travel := self.travel_time(direction):
            return travel * (1 + OVERRUN_SHARE) + OVERRUN
        return MAX_TRAVEL

    async def _switch_on(self, direction: int) -> bool:
        """Switch on one relay, after the other one is off. False if there is a newer command."""
        self._cancel_timer()
        if self._direction == direction and not self._unsure:
            self._driving = True
            return True
        command = self.command
        await self._switch_off()
        stopped_direction, stopped_at = self._stopped
        pause = stopped_at + REVERSE_PAUSE - self._loop.time()
        if stopped_direction == -direction and pause > 0:
            await asyncio.sleep(pause)
        if command != self.command:
            return False
        self._check_contact(direction)
        self._driving = True
        await self._write(self._up if direction == UP else self._down, True)
        try:
            # The door may have been opened while the relay was switched
            self._check_contact(direction)
        except ShutterLockedError:
            await self._switch_off()
            raise
        return True

    def _check_contact(self, direction: int) -> None:
        """Raise an error if the contact forbids this direction."""
        if direction == DOWN and self.locked and not self._ignore_contact:
            raise ShutterLockedError

    async def _switch_off(self) -> None:
        """Switch off both relays."""
        self._cancel_timer()
        unsure = self._unsure
        for relay in (self._up, self._down):
            if relay.value or unsure:
                await self._write(relay, False)
        self._unsure = False
        self._driving = False

    async def _write(self, relay: DigitalOutput, value: bool) -> None:
        """Switch a relay. After an error, switching off is repeated until it succeeds."""
        self._switching = True
        try:
            await relay.write(value)
        except BaseException:
            self._unsure = True
            self._finish_in(RETRY_DELAY)
            raise
        finally:
            self._switching = False

    def _finish_in(self, seconds: float, then: float | None = None) -> None:
        """Stop after a time and then drive to the next target, if there is one."""
        self._cancel_timer()
        command = self.command

        def finish() -> None:
            self._timer = None
            self._hass.async_create_background_task(
                self._finish(command, then), f"{DOMAIN} shutter"
            )

        self._timer = self._loop.call_later(seconds, finish)

    async def _finish(self, command: int, then: float | None) -> None:
        """End a drive."""
        async with self._lock:
            if command != self.command and not self._unsure:
                return
            repeated = self._unsure
            try:
                await self._switch_off()
                if then is None or command != self.command:
                    return
                await self._drive_to(then)
            except ShutterLockedError:
                _LOGGER.info("%s stays up: its contact is open", self.subentry.title)
            except ModbusError as e:
                if not repeated:
                    _LOGGER.warning(
                        "%s could not be switched, switching off is repeated: %s",
                        self.subentry.title,
                        e,
                    )

    def _cancel_timer(self) -> None:
        """Forget the planned stop."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    @callback
    def _contact_changed(self, _: Event[EventStateChangedData]) -> None:
        """Stop on the way down when the door is opened."""
        if (
            self.locked
            and self._direction == DOWN
            and self._driving
            and not self._ignore_contact
        ):
            self._hass.async_create_background_task(
                self._stop_at_contact(), f"{DOMAIN} contact"
            )

    async def _stop_at_contact(self) -> None:
        """Stop because of the contact."""
        _LOGGER.info("%s stops: its contact is open", self.subentry.title)
        try:
            await self.async_stop()
        except ModbusError as e:
            _LOGGER.warning("%s was not stopped: %s", self.subentry.title, e)

    @callback
    def _relay_changed(self, *_: Any) -> None:
        """Calculate the position whenever the shutter starts or stops."""
        up, down = self._up.value, self._down.value
        direction = up - down
        if up and down:
            # Only another program can do this, and nobody knows what the motor does
            self._position = None
        if direction == self._direction:
            return
        now, old = self._loop.time(), self._direction
        if old:
            at_end = now - self._since >= self._full_time(old) - 0.05
            self._position = (
                (OPEN if old == UP else CLOSED) if at_end else self.position
            )
            self._stopped = (old, now)
        self._direction, self._since = direction, now
        if direction:
            self.last_direction = direction
        if not self._switching:
            # Another program has taken over
            self.command += 1
            self._cancel_timer()
            self._driving = False
        self._save()
        self._report()

    def _report(self) -> None:
        """Tell the entities, while moving again and again."""
        if self._report_timer is not None:
            self._report_timer.cancel()
            self._report_timer = None
        if self._direction:
            self._report_timer = self._loop.call_later(REPORT_INTERVAL, self._report)
        for func in list(self._subscribers):
            func()


def seconds_field() -> NumberSelector:
    """Return a field for a time."""
    return NumberSelector(
        NumberSelectorConfig(
            mode=NumberSelectorMode.BOX,
            min=1,
            max=MAX_TRAVEL,
            step=0.1,
            unit_of_measurement="s",
        )
    )


class ShutterFlow(ConfigSubentryFlow):
    """Add or change a shutter. Nothing moves, except to learn the times if wanted."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add one."""
        return self._edit("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change one."""
        return self._edit("reconfigure", user_input)

    def _edit(self, step: str, user_input: dict[str, Any] | None) -> SubentryFlowResult:
        """Ask for everything and store it."""
        entry: WagoConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        old = None
        values = user_input or {}
        if self.source == SOURCE_RECONFIGURE:
            old = self._get_reconfigure_subentry()
            values = user_input or {CONF_NAME: old.title, **old.data}
        modules = {
            input_key(module, channel): (module, channel)
            for module, channel in channels_of(entry.runtime_data, DigitalOutput)
            if (found := find_shutter(entry, module, channel)) is None
            or (old and found.subentry_id == old.subentry_id)
        }
        if len(modules) < 2:
            return self.async_abort(reason="no_channel")

        errors: dict[str, str] = {}
        if user_input is not None:
            data = dict(user_input)
            title = data.pop(CONF_NAME).strip()
            learn = data.pop(CONF_LEARN, False)
            if not title:
                errors[CONF_NAME] = "no_name"
            elif data[CONF_UP] == data[CONF_DOWN]:
                errors[CONF_DOWN] = "same"
            elif (CONF_UP_TIME in data) != (CONF_DOWN_TIME in data):
                missing = CONF_DOWN_TIME if CONF_UP_TIME in data else CONF_UP_TIME
                errors[missing] = "both_times"
            elif learn and CONF_CURRENT not in data:
                errors[CONF_CURRENT] = "needs_sensor"
            else:
                data[CONF_MODULE] = modules[data[CONF_UP]][0].index
                if old is not None:
                    return self.async_update_and_abort(
                        entry, old, title=title, data=data
                    )
                if learn:
                    self.hass.data.setdefault(TO_LEARN, set()).add(
                        (entry.entry_id, data[CONF_UP])
                    )
                return self.async_create_entry(title=title, data=data)

        relay = SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(
                        value=key,
                        label=f"{module.index} ({module.type.name}): "
                        f"{channel.config.index}",
                    )
                    for key, (module, channel) in modules.items()
                ],
                mode=SelectSelectorMode.DROPDOWN,
            )
        )
        fields: dict[Any, Any] = {
            probatio.Required(CONF_NAME): TextSelector(),
            probatio.Required(CONF_UP): relay,
            probatio.Required(CONF_DOWN): relay,
            probatio.Optional(CONF_UP_TIME): seconds_field(),
            probatio.Optional(CONF_DOWN_TIME): seconds_field(),
            probatio.Optional(CONF_CONTACT): EntitySelector(
                EntitySelectorConfig(domain="binary_sensor")
            ),
            probatio.Optional(CONF_CURRENT): EntitySelector(
                EntitySelectorConfig(
                    filter=[{"domain": "sensor", "device_class": ["current", "power"]}]
                )
            ),
        }
        if old is None:
            fields[probatio.Optional(CONF_LEARN, default=False)] = BooleanSelector()
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(fields), values
            ),
            errors=errors,
        )
