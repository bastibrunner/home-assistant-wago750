"""Test shutters at two relays."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import timedelta
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from core.simulator import WagoSimulator
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wago750 import learning, shutters
from custom_components.wago750.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigSubentry
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util

from .conftest import SetUp
from .test_entities import wait_for

COVER = "cover.kueche"
CONTACT = "binary_sensor.door"
SENSOR = "sensor.current"
UP, DOWN = 1, 2  # outputs of the module


class Motor:
    """A shutter with end switches that watches its relays."""

    def __init__(self, plc: WagoSimulator, up: float = 1.0, down: float = 0.8) -> None:
        """Connect the motor."""
        self.plc = plc
        self.times = {UP: up, DOWN: down}
        self.position = 100.0
        self.both = False
        self.load = 2.0
        self.starts: list[tuple[int, float]] = []
        self.stops: list[float] = []
        self._last = [False, False]

    @property
    def running(self) -> bool:
        """Whether the motor needs current."""
        up, down = self.plc.coils[UP], self.plc.coils[DOWN]
        return (up and self.position < 100) or (down and self.position > 0)

    @property
    def current(self) -> float:
        """Current of the whole house."""
        return self.load + (0.8 if self.running else 0)

    async def run(self) -> None:
        """Move with the relays."""
        loop = asyncio.get_running_loop()
        before = loop.time()
        while True:
            await asyncio.sleep(0.002)
            now = loop.time()
            up, down = relays = self.plc.coils[UP], self.plc.coils[DOWN]
            self.both |= up and down
            for relay, old, new in zip((UP, DOWN), self._last, relays, strict=True):
                if new and not old:
                    self.starts.append((relay, now))
                if old and not new:
                    self.stops.append(now)
            self._last = list(relays)
            change = up / self.times[UP] - down / self.times[DOWN]
            self.position += (now - before) * 100 * change
            self.position = min(max(self.position, 0), 100)
            before = now


@pytest.fixture
async def motor(plc: WagoSimulator) -> AsyncGenerator[Motor]:
    """Run a motor; both relays must never be on."""
    result = Motor(plc)
    task = asyncio.create_task(result.run())
    yield result
    task.cancel()
    assert not result.both


REAL_TIMES = {
    name: getattr(learning, name)
    for name in ("START_TIMEOUT", "END_TIME", "SHORTEST_TRAVEL", "TOLERANCE")
}


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten all times."""
    for name, value in {
        "OVERRUN": 0.1,
        "REVERSE_PAUSE": 0.2,
        "MAX_TRAVEL": 3.0,
        "RETRY_DELAY": 0.1,
        "REPORT_INTERVAL": 0.05,
    }.items():
        monkeypatch.setattr(shutters, name, value)
    for name, value in {
        "SAMPLE_INTERVAL": 0.01,
        "QUIET_TIME": 0.1,
        "START_TIMEOUT": 0.3,
        "END_TIME": 0.1,
        "SHORTEST_TRAVEL": 0.3,
        "TOLERANCE": 0.15,
        "MAX_TRAVEL": 3.0,
    }.items():
        monkeypatch.setattr(learning, name, value)


async def add(
    hass: HomeAssistant, entry: MockConfigEntry, *, times: bool = True, **data: Any
) -> str:
    """Add the shutter and return the id of its subentry."""
    if times:
        data = {"up_time": 1.0, "down_time": 0.8, **data}
    subentry = ConfigSubentry(
        data=MappingProxyType({"up": "2:1", "down": "2:2", "module": 2, **data}),
        subentry_type="shutter",
        title="Kueche",
        unique_id=None,
    )
    hass.config_entries.async_add_subentry(entry, subentry)
    await hass.async_block_till_done()
    return subentry.subentry_id


async def call(
    hass: HomeAssistant, service: str, context: Context | None = None, **data: Any
) -> None:
    """Call an action for the shutter."""
    domain = DOMAIN if service == "move_shutter" else "cover"
    await hass.services.async_call(
        domain, service, {"entity_id": COVER, **data}, blocking=True, context=context
    )


def shown(hass: HomeAssistant) -> tuple[str, int | None]:
    """Return state and position."""
    state = hass.states.get(COVER)
    return state.state, state.attributes.get("current_position")


async def test_dialog(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """The dialog checks the input; the relays are no switches any more."""
    entry = await set_up()
    registry = er.async_get(hass)
    switches = [("switch", DOMAIN, f"wago_2_do_{i}_digital_out") for i in range(4)]
    assert all(registry.async_get_entity_id(*switch) for switch in switches)
    flows = hass.config_entries.subentries
    flow = await flows.async_init(
        (entry.entry_id, "shutter"), context={"source": SOURCE_USER}
    )
    data: dict[str, Any] = {"name": "Kueche", "up": "2:1", "down": "2:2"}
    for wrong, error in (
        ({"name": " "}, {"name": "no_name"}),
        ({"down": "2:1"}, {"down": "same"}),
        ({"up_time": 2}, {"down_time": "both_times"}),
        ({"learn": True}, {"current_sensor": "needs_sensor"}),
    ):
        flow = await flows.async_configure(flow["flow_id"], {**data, **wrong})
        assert flow["errors"] == error
    await flows.async_configure(flow["flow_id"], data)
    await hass.async_block_till_done()
    left = [bool(registry.async_get_entity_id(*switch)) for switch in switches]
    assert left == [True, False, False, True]
    assert shown(hass) == ("unknown", None)

    (subentry_id,) = entry.subentries
    flow = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    flow = await flows.async_configure(
        flow["flow_id"], {**data, "up_time": 2.1, "down_time": 2}
    )
    assert flow["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    # Positions are possible at once
    assert hass.states.get(COVER).attributes["supported_features"] == 15
    assert not any(plc.coils)
    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert all(registry.async_get_entity_id(*switch) for switch in switches)


async def test_positions(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """The first full drive finds the position, later ones go to every position."""
    motor.position = 40
    entry = await set_up()
    await add(hass, entry)
    assert shown(hass) == ("unknown", None)
    await call(hass, "close_cover")
    assert shown(hass) == ("closing", None)
    await wait_for(lambda: shown(hass) == ("closed", 0))
    assert motor.position == 0

    await call(hass, "set_cover_position", position=60)
    seen = set()
    while shown(hass)[0] == "opening":
        seen.add(shown(hass)[1])
        await asyncio.sleep(0.01)
    assert len(seen) > 3
    assert shown(hass)[1] == pytest.approx(60, abs=4)
    assert motor.position == pytest.approx(60, abs=6)
    await call(hass, "set_cover_position", position=30)
    await wait_for(lambda: shown(hass)[0] == "open")
    assert motor.position == pytest.approx(30, abs=8)

    # The end corrects errors, as the drive takes longer than calculated
    motor.position = 24
    await call(hass, "open_cover")
    await wait_for(lambda: shown(hass) == ("open", 100))
    assert motor.position == 100

    # The position survives a restart, but not one in the middle of a drive
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert shown(hass) == ("open", 100)


async def test_unknown_position_goes_up_first(
    hass: HomeAssistant, motor: Motor, set_up: SetUp
) -> None:
    """A target between the ends needs a known position first."""
    motor.position = 10
    await add(hass, await set_up())
    await call(hass, "set_cover_position", position=50)
    await wait_for(lambda: len(motor.stops) == 2)
    assert [relay for relay, _ in motor.starts] == [UP, DOWN]
    assert motor.position == pytest.approx(50, abs=6)


async def test_new_commands(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """The same direction only changes the target, the other one needs a pause."""
    await add(hass, await set_up())
    await call(hass, "close_cover")
    await asyncio.sleep(0.2)
    await call(hass, "set_cover_position", position=0)
    assert len(motor.starts) == 1
    assert not motor.stops
    await call(hass, "open_cover")
    await asyncio.sleep(0.05)
    assert motor.starts[1][1] - motor.stops[0] >= 0.19
    await call(hass, "stop_cover")
    assert not any(plc.coils)
    # The latest of several commands counts, even during the pause
    await asyncio.gather(
        *(call(hass, f"{name}_cover") for name in ("close", "open", "close"))
    )
    await call(hass, "stop_cover")
    await asyncio.sleep(0.4)
    assert not any(plc.coils)


async def test_other_program(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """The position follows relays that are switched by another program."""
    await add(hass, await set_up())
    await call(hass, "open_cover")
    await wait_for(lambda: shown(hass) == ("open", 100))
    plc.coils[DOWN] = True
    await wait_for(lambda: shown(hass)[0] == "closing")
    await asyncio.sleep(0.4)
    plc.coils[DOWN] = False
    await wait_for(lambda: shown(hass)[0] == "open")
    assert shown(hass)[1] == pytest.approx(motor.position, abs=8)
    # It ends a drive that was started here, which is not continued
    await call(hass, "close_cover")
    plc.coils[DOWN] = False
    await wait_for(lambda: shown(hass)[0] == "open")
    await asyncio.sleep(0.3)
    assert not any(plc.coils)


async def test_contact(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """With an open door the shutter only goes up, unless this is ignored."""
    hass.states.async_set(CONTACT, "off")
    await add(hass, await set_up(), contact=CONTACT)
    await call(hass, "open_cover")
    await wait_for(lambda: shown(hass) == ("open", 100))
    hass.states.async_set(CONTACT, "on")
    # An automation goes on, a person gets an error
    await call(hass, "close_cover")
    user = await hass.auth.async_create_user("Test", group_ids=["system-admin"])
    with pytest.raises(ServiceValidationError):
        await call(hass, "set_cover_position", Context(user_id=user.id), position=50)
    hass.states.async_set(CONTACT, "unavailable")
    await call(hass, "close_cover")
    assert not any(plc.coils)

    await call(hass, "move_shutter", position=50, ignore_contact=True)
    hass.states.async_set(CONTACT, "on")
    await wait_for(lambda: shown(hass)[0] == "open")
    assert motor.position == pytest.approx(50, abs=6)
    await call(hass, "move_shutter", position=20)
    assert not any(plc.coils)

    # The door is opened on the way down
    hass.states.async_set(CONTACT, "off")
    await call(hass, "close_cover")
    assert plc.coils[DOWN]
    hass.states.async_set(CONTACT, "on")
    await wait_for(lambda: not any(plc.coils))
    assert motor.position > 30
    await call(hass, "open_cover")
    assert plc.coils[UP]


async def test_contact_during_pause(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """A door that is opened before the motor turns around keeps the shutter up."""
    hass.states.async_set(CONTACT, "off")
    motor.position = 0
    await add(hass, await set_up(), contact=CONTACT)
    await call(hass, "open_cover")
    await asyncio.sleep(0.2)
    task = asyncio.create_task(call(hass, "close_cover"))
    await wait_for(lambda: not any(plc.coils))
    hass.states.async_set(CONTACT, "on")
    await task
    await asyncio.sleep(0.4)
    assert [relay for relay, _ in motor.starts] == [UP]


async def test_contact_while_learning(
    hass: HomeAssistant, sensor: Motor, set_up: SetUp
) -> None:
    """A door that is opened on the way up ends learning before the next way down."""
    hass.states.async_set(CONTACT, "off")
    sensor.position = 0
    entry = await set_up()
    subentry_id = await add(hass, entry, current_sensor=SENSOR, contact=CONTACT)
    await press(hass, subentry_id)
    await wait_for(lambda: sensor.plc.coils[UP])
    hass.states.async_set(CONTACT, "on")
    await finished(hass)
    assert [relay for relay, _ in sensor.starts] == [UP]
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"learning_failed_{subentry_id}")
    assert issue.translation_key == "learning_locked"


async def test_lost_connection(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """A relay that could not be switched off is switched off later."""
    await add(hass, await set_up())
    await call(hass, "open_cover")
    await plc.stop()
    with pytest.raises(HomeAssistantError):
        await call(hass, "stop_cover")
    assert plc.coils[UP]
    await asyncio.sleep(0.3)
    await plc.start()
    await wait_for(lambda: not any(plc.coils))


async def test_unload_stops(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """Nothing keeps moving without the integration, except for other programs."""
    entry = await set_up()
    await add(hass, entry)
    await call(hass, "close_cover")
    await hass.config_entries.async_unload(entry.entry_id)
    assert not any(plc.coils)
    plc.coils[DOWN] = True
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert plc.coils[DOWN]
    await hass.config_entries.async_unload(entry.entry_id)
    assert plc.coils[DOWN]
    plc.coils[DOWN] = False


async def test_crash(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    plc: WagoSimulator,
    set_up: SetUp,
) -> None:
    """A relay left on by a crash is switched off, and the position is unknown."""
    entry = await set_up()
    subentry_id = await add(hass, entry)
    await hass.config_entries.async_unload(entry.entry_id)
    key = f"{DOMAIN}.shutters.{entry.entry_id}"
    hass_storage[key]["data"][subentry_id] |= {"position": None, "driving": True}
    plc.coils[UP] = True
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not any(plc.coils)
    assert shown(hass) == ("unknown", None)


@pytest.fixture
async def sensor(hass: HomeAssistant, motor: Motor) -> AsyncGenerator[Motor]:
    """Report the current like another integration."""

    async def report() -> None:
        while True:
            hass.states.async_set(
                SENSOR, str(motor.current), {"unit_of_measurement": "A"}
            )
            await asyncio.sleep(0.02)

    task = asyncio.create_task(report())
    yield motor
    task.cancel()


def learn_button(hass: HomeAssistant, subentry_id: str) -> str:
    """Return the button."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "button", DOMAIN, f"wago_{subentry_id}_learn"
    )
    assert entity_id
    return entity_id


async def press(hass: HomeAssistant, subentry_id: str) -> None:
    """Start to learn."""
    await hass.services.async_call(
        "button", "press", {"entity_id": learn_button(hass, subentry_id)}, blocking=True
    )


def learning_now(hass: HomeAssistant) -> bool:
    """Whether the times are being measured."""
    return hass.states.get(COVER).attributes["learning"]


async def finished(hass: HomeAssistant) -> None:
    """Wait for the end of learning."""
    async with asyncio.timeout(20):
        while not learning_now(hass):
            await asyncio.sleep(0.01)
        while learning_now(hass):
            await asyncio.sleep(0.01)


async def test_learn_in_dialog(
    hass: HomeAssistant, sensor: Motor, set_up: SetUp
) -> None:
    """A new shutter learns its times from any sensor right away."""
    sensor.position = 30
    entry = await set_up()
    await asyncio.sleep(0.05)
    flows = hass.config_entries.subentries
    flow = await flows.async_init(
        (entry.entry_id, "shutter"), context={"source": SOURCE_USER}
    )
    await flows.async_configure(
        flow["flow_id"],
        {
            "name": "Kueche",
            "up": "2:1",
            "down": "2:2",
            "current_sensor": SENSOR,
            "learn": True,
        },
    )
    await wait_for(lambda: hass.states.get(COVER) is not None)
    await finished(hass)
    (subentry,) = entry.subentries.values()
    assert subentry.data["up_time"] == pytest.approx(1.0, abs=0.1)
    assert subentry.data["down_time"] == pytest.approx(0.8, abs=0.1)
    assert shown(hass) == ("open", 100)
    assert "learn" not in subentry.data


async def test_learn_with_own_sensor(
    hass: HomeAssistant, plc: WagoSimulator, motor: Motor, set_up: SetUp
) -> None:
    """A reading of the coupler is used directly; afterwards the position is as before."""
    entry = await set_up()
    reading = ConfigSubentry(
        data=MappingProxyType(
            {
                "channel": "3:0",
                "module": 3,
                "quantity": "current",
                "signal": "full",
                "low": 0,
                "high": 80,
            }
        ),
        subentry_type="reading",
        title="Phase",
        unique_id=None,
    )
    hass.config_entries.async_add_subentry(entry, reading)
    await hass.async_block_till_done()

    async def measure() -> None:
        while True:
            plc.inputs[0] = round(motor.current / 80 * 32760)
            await asyncio.sleep(0.005)

    task = asyncio.create_task(measure())
    subentry_id = await add(
        hass, entry, up_time=0.5, down_time=0.5, current_sensor="sensor.phase"
    )
    await call(hass, "open_cover")
    await wait_for(lambda: shown(hass) == ("open", 100))
    motor.position = 100
    await call(hass, "close_cover")
    await wait_for(lambda: shown(hass) == ("closed", 0))
    await press(hass, subentry_id)
    with pytest.raises(ServiceValidationError):
        await press(hass, subentry_id)
    await finished(hass)
    task.cancel()
    times = entry.subentries[subentry_id].data
    assert times["up_time"] == pytest.approx(1.0, abs=0.1)
    await wait_for(lambda: shown(hass) == ("closed", 0))
    assert motor.position == 0


async def test_learn_fails(hass: HomeAssistant, sensor: Motor, set_up: SetUp) -> None:
    """Without a clear result the old times stay, and the user is told why."""
    entry = await set_up()
    subentry_id = await add(hass, entry, current_sensor=SENSOR)
    issues = ir.async_get(hass)
    issue = (DOMAIN, f"learning_failed_{subentry_id}")

    # The motor is not at the measured phase
    sensor.plc, real = WagoSimulator.with_modules(0x8402), sensor.plc
    await press(hass, subentry_id)
    await finished(hass)
    assert issues.async_get_issue(*issue).translation_key == "learning_no_current"
    assert not any(real.coils)
    sensor.plc = real

    # Another device starts during every drive and stays on
    await press(hass, subentry_id)
    for relay in (DOWN, UP):
        await wait_for(lambda relay=relay: sensor.plc.coils[relay])
        if relay == DOWN:
            await asyncio.sleep(0.3)
            sensor.load += 9
            async with asyncio.timeout(5):
                while sensor.plc.coils[DOWN]:
                    await asyncio.sleep(0.01)
    await asyncio.sleep(0.3)
    sensor.load += 9
    await finished(hass)
    assert issues.async_get_issue(*issue).translation_key == "learning_no_end"
    assert not any(real.coils)
    assert entry.subentries[subentry_id].data["up_time"] == 1.0

    # A command from someone else ends it without an error
    await press(hass, subentry_id)
    await wait_for(lambda: sensor.plc.coils[DOWN])
    await call(hass, "open_cover")
    await finished_or_idle(hass)
    assert sensor.plc.coils[UP]
    await wait_for(lambda: shown(hass)[0] == "open")

    await press(hass, subentry_id)
    await finished(hass)
    assert issues.async_get_issue(*issue) is None


def drive(
    motor: float, pulses: list[tuple[float, float]], step: float = 2.0
) -> learning.Detector:
    """Simulate the current of a drive; pulses are times of another device."""

    def current(time: float) -> float:
        other = any(start <= time < end for start, end in pulses)
        running = 0.5 <= time < 0.5 + motor
        return -0.3 + step * (running or other) + 0.1 * (round(time * 10) % 3 - 1)

    detector = learning.Detector([current(i / 10 - 8) for i in range(80)], 0.15)
    for i in range(400):
        if detector.add(i / 10, current(i / 10)):
            break
    return detector


@pytest.mark.parametrize(
    "pulses",
    [
        [],
        [(-4, -1.5)],  # before the drive
        [(-2, 1)],  # while the motor starts
        [(8, 10.5)],
        [(21.5, 24)],  # shortly after the end
    ],
)
def test_other_device(pulses: list[tuple[float, float]], real_times: None) -> None:
    """Another device that needs as much current for some seconds does not matter."""
    assert drive(20, pulses).seconds == pytest.approx(20, abs=0.7)


def test_only_other_device(real_times: None) -> None:
    """At an end the motor does not start; another device is not mistaken for it."""
    assert drive(0, [(-6, -3.5), (1, 4)]).seconds is None


def test_slow_power_sensor(real_times: None) -> None:
    """The consumption of a house every two seconds is enough."""

    def power(time: float) -> float:
        reported = time // 2 * 2
        noise = (-12, 9, 3, -5, 14, 0, -8)[int(reported // 2) % 7]
        return 590 + noise + 95 * (2 <= reported < 22)

    detector = learning.Detector([power(i / 10 - 12) for i in range(120)], 30)
    for i in range(400):
        if detector.add(i / 10, power(i / 10)):
            break
    assert detector.seconds == pytest.approx(20, abs=2)


async def test_disturbed_drive(
    hass: HomeAssistant, sensor: Motor, set_up: SetUp
) -> None:
    """A single drive without a result is repeated."""
    entry = await set_up()
    subentry_id = await add(hass, entry, times=False, current_sensor=SENSOR)
    await press(hass, subentry_id)
    await wait_for(lambda: sensor.plc.coils[DOWN])
    await asyncio.sleep(0.3)
    sensor.load = 9
    await finished(hass)
    times = entry.subentries[subentry_id].data
    assert times["up_time"] == pytest.approx(1.0, abs=0.1)
    assert times["down_time"] == pytest.approx(0.8, abs=0.1)
    assert len([1 for relay, _ in sensor.starts if relay == DOWN]) == 3


def test_agreeing(real_times: None) -> None:
    """A single wrong drive is left out."""
    assert learning.agreeing([20.0, 23.0, 20.4]) == pytest.approx(20.2)
    assert learning.agreeing([20.0, 23.0]) is None
    assert learning.agreeing([20.0, 23.0], 2.5) == pytest.approx(21.5)
    assert learning.agreeing([20.0]) is None


@pytest.fixture
def real_times(monkeypatch: pytest.MonkeyPatch, fast: None) -> None:
    """Undo the shortened times."""
    for name, value in REAL_TIMES.items():
        monkeypatch.setattr(learning, name, value)


async def finished_or_idle(hass: HomeAssistant) -> None:
    """Wait until nothing is learned any more."""
    await wait_for(lambda: not learning_now(hass))


async def test_automatic(
    hass: HomeAssistant,
    sensor: Motor,
    set_up: SetUp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shutters learn on their own only when everybody is away at the right time."""
    monkeypatch.setattr(learning, "AUTO_CHECK", timedelta(seconds=0.05))
    now = dt_util.now()
    clock = {"now": now.replace(hour=9, minute=0)}
    monkeypatch.setattr(learning.dt_util, "now", lambda *_: clock["now"])
    hass.states.async_set("person.a", "not_home")
    hass.states.async_set("person.b", "home")
    options = {
        "auto_learn": True,
        "persons": ["person.a", "person.b"],
        "learn_from": "10:00:00",
        "learn_to": "15:00:00",
    }
    entry = await set_up(options=options)
    subentry_id = await add(hass, entry, times=False, current_sensor=SENSOR)

    async def stays_quiet() -> None:
        await asyncio.sleep(0.3)
        assert not sensor.starts

    await stays_quiet()
    clock["now"] = now.replace(hour=12)
    await stays_quiet()
    hass.states.async_set("person.b", "unknown")
    await stays_quiet()
    hass.states.async_set("person.b", "work")
    await finished(hass)
    assert "up_time" in entry.subentries[subentry_id].data
    count = len(sensor.starts)
    await asyncio.sleep(0.3)
    assert len(sensor.starts) == count


def test_translations() -> None:
    """Both languages have the same texts."""

    def keys(value: Any, path: str = "") -> set[str]:
        if not isinstance(value, dict):
            return {path}
        return {
            key for name, item in value.items() for key in keys(item, f"{path}.{name}")
        }

    folder = Path(shutters.__file__).parent / "translations"
    german, english = (
        json.loads((folder / f"{name}.json").read_text()) for name in ("de", "en")
    )
    assert keys(german) == keys(english)
