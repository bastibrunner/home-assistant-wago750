"""Test all entities against the simulated coupler."""

import asyncio
from collections.abc import Callable
import json
from pathlib import Path

from core.dali_simulator import DaliModule
from core.simulator import WagoSimulator
import pytest

from custom_components.wago750.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import SetUp


async def wait_for(condition: Callable[[], bool]) -> None:
    """Wait until the condition is true."""
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def entity(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    """Return the entity id."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(platform, DOMAIN, f"wago_{unique_id}")
    assert entity_id is not None, unique_id
    return entity_id


def state(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the state."""
    found = hass.states.get(entity_id)
    return found.state if found else None


async def test_channels(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """Inputs are shown, outputs are written."""
    plc.inputs[1] = 0xFFFF
    plc.inputs[5] = 1234
    await set_up()
    digital = entity(hass, "binary_sensor", "1_di_3_digital_in")
    assert state(hass, digital) == "off"
    plc.discrete[3] = True
    await wait_for(lambda: state(hass, digital) == "on")
    assert state(hass, entity(hass, "sensor", "3_459_1_int16_in")) == "-1"
    assert state(hass, entity(hass, "sensor", "5_404_0_counter_32bit")) == "1234"

    switch = entity(hass, "switch", "2_do_1_digital_out")
    for service, expected in (("turn_on", True), ("turn_off", False)):
        await hass.services.async_call(
            "switch", service, {"entity_id": switch}, blocking=True
        )
        assert plc.coils == [False, expected, False, False]
        assert state(hass, switch) == ("on" if expected else "off")

    number = entity(hass, "number", "4_559_2_int16_out")
    assert hass.states.get(number).attributes["min"] == 0
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number, "value": 500}, blocking=True
    )
    assert plc.holding[2] == 500


async def test_connection_lost(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp
) -> None:
    """Entities become unavailable and return; commands report the error."""
    await set_up()
    switch = entity(hass, "switch", "2_do_1_digital_out")
    await plc.stop()
    await wait_for(lambda: state(hass, switch) == "unavailable")
    # Home Assistant skips unavailable entities, so the entity is called directly
    component = hass.data["entity_components"]["switch"]
    with pytest.raises(HomeAssistantError):
        await component.get_entity(switch).async_turn_on()
    await plc.start()
    await wait_for(lambda: state(hass, switch) == "off")


async def test_retry(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """A coupler that is not reachable is tried again later."""
    await plc.stop()
    entry = await set_up()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_button(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """Gestures become events; a reconnection does not repeat them."""
    await set_up(buttons=["1:2"])
    button = entity(hass, "event", "1_di_2_digital_in")
    assert state(hass, button) == "unknown"
    plc.discrete[2] = True
    await asyncio.sleep(0.1)
    plc.discrete[2] = False
    await wait_for(lambda: state(hass, button) != "unknown")
    pressed = hass.states.get(button)
    assert pressed.attributes["event_type"] == "pressed"
    await plc.stop()
    await wait_for(lambda: state(hass, button) == "unavailable")
    await plc.start()
    await wait_for(lambda: state(hass, button) == pressed.state)


async def test_adjusted_inputs(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp
) -> None:
    """Inverted inputs, and a button that does not wait for a second press."""
    plc.discrete[1] = True
    options = {"immediate": ["1:1"], "inverted": ["1:1", "1:3"]}
    await set_up(buttons=["1:1", "1:2"], options=options)
    contact = entity(hass, "binary_sensor", "1_di_3_digital_in")
    assert state(hass, contact) == "on"
    plc.discrete[3] = True
    await wait_for(lambda: state(hass, contact) == "off")

    button, other = (entity(hass, "event", f"1_di_{i}_digital_in") for i in (1, 2))
    assert "double_tap" not in hass.states.get(button).attributes["event_types"]
    assert "double_tap" in hass.states.get(other).attributes["event_types"]
    await asyncio.sleep(1)
    assert state(hass, button) == "unknown", "at rest the button is not pressed"
    plc.discrete[1] = False
    await asyncio.sleep(0.15)
    plc.discrete[1] = True
    async with asyncio.timeout(0.3):  # less than the time for a double tap
        while state(hass, button) == "unknown":
            await asyncio.sleep(0.01)
    assert hass.states.get(button).attributes["event_type"] == "pressed"


async def test_dali_needs_consent(
    hass: HomeAssistant, dali: DaliModule, plc: WagoSimulator, set_up: SetUp
) -> None:
    """Without the option nothing is sent to the DALI module."""
    await set_up()
    await asyncio.sleep(0.2)
    assert not dali.log
    assert not [request for request in plc.requests if request[0] in (15, 16)]
    assert not hass.states.async_entity_ids("light")


async def test_dali(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """Lamps, groups and scenes are controlled and follow each other."""
    await set_up(dali=True)
    lamp5, lamp6 = (entity(hass, "light", f"6_641_{n}_dali") for n in (5, 6))
    group = entity(hass, "light", "6_641_group_2")
    assert len(hass.states.async_entity_ids("light")) == 3
    assert (state(hass, lamp5), state(hass, lamp6)) == ("on", "off")
    assert hass.states.get(lamp5).attributes["brightness"] == 100
    failure = entity(hass, "binary_sensor", "6_641_6_dali_lamp_failure")
    assert state(hass, failure) == "on"

    async def call(domain: str, service: str, entity_id: str, **data: int) -> None:
        data = {"entity_id": entity_id, **data}
        await hass.services.async_call(domain, service, data, blocking=True)

    await call("light", "turn_on", group, brightness=255)
    assert [lamp.level for lamp in dali.lamps.values()] == [254, 254]
    await wait_for(lambda: state(hass, lamp6) == "on")
    await call("light", "turn_off", group)
    assert [lamp.level for lamp in dali.lamps.values()] == [0, 0]
    await wait_for(lambda: state(hass, lamp5) == "off")
    await call("light", "turn_on", lamp5, brightness=1)
    assert dali.lamps[5].level == 1

    await wait_for(lambda: len(hass.states.async_entity_ids("scene")) == 1)
    await call("scene", "turn_on", entity(hass, "scene", "6_641_scene_3"))
    assert [lamp.level for lamp in dali.lamps.values()] == [80, 0]
    await wait_for(lambda: hass.states.get(lamp5).attributes["brightness"] == 80)


async def test_names(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """Devices are connected and named."""
    await set_up(dali=True, buttons=["1:0"])
    devices = {
        device.name: device
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), "wago")
    }
    assert {"WAGO", "Module 1 (DI)", "Module 6 (641)", "DALI lamp 5"} <= devices.keys()
    assert devices["DALI lamp 5"].via_device_id == devices["Module 6 (641)"].id
    assert devices["Module 6 (641)"].via_device_id == devices["WAGO"].id
    group = hass.states.get(entity(hass, "light", "6_641_group_2"))
    assert group.attributes["friendly_name"] == "Module 6 (641) Group 2"


def test_translations_match() -> None:
    """Both languages have the same texts."""

    def keys(value: object, path: str = "") -> set[str]:
        if not isinstance(value, dict):
            return {path}
        return {k for key, v in value.items() for k in keys(v, f"{path}/{key}")}

    folder = Path(__file__).parents[1] / "custom_components/wago750/translations"
    english, german = (
        keys(json.loads((folder / f"{name}.json").read_text())) for name in ("en", "de")
    )
    assert english == german
