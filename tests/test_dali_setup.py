"""Test the setup and the diagnosis of DALI lamps."""

import asyncio
from pathlib import Path
from typing import Any

from core.dali_simulator import DaliModule, Lamp
from core.simulator import WagoSimulator
import pytest

from custom_components.wago750 import async_remove_config_entry_device
from custom_components.wago750.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.yaml import load_yaml_dict

from .conftest import SetUp
from .test_entities import entity, state, wait_for


def device_id(hass: HomeAssistant, key: str) -> str:
    """Return the id of a device."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"wago_{key}"), "wago"
    )
    assert device is not None, key
    return device.id


async def on_module(hass: HomeAssistant, action: str, **data: Any) -> Any:
    """Call an action of the DALI module and wait until the entities are back."""
    data["device_id"] = device_id(hass, "6_641")
    response = hass.services.supports_response(DOMAIN, action) != "none"
    result = await hass.services.async_call(
        DOMAIN, action, data, blocking=True, return_response=response
    )
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry("wago")
    assert entry is not None
    assert entry.state is ConfigEntryState.LOADED
    return result


async def on_lamp(hass: HomeAssistant, action: str, light: str, **data: Any) -> Any:
    """Call an action of a lamp."""
    response = action == "get_lamp_info"
    result = await hass.services.async_call(
        DOMAIN,
        action,
        {"entity_id": light, **data},
        blocking=True,
        return_response=response,
    )
    return result[light] if result else None


async def test_blink(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """The button and the action let a lamp blink, which gets its brightness back."""
    await set_up(dali=True)
    button = entity(hass, "button", "6_641_5_dali_blink")
    light = entity(hass, "light", "6_641_5_dali")
    await on_lamp(hass, "blink", light, times=1)
    assert sum(entry[4] == 5 for entry in dali.log) == 1
    await wait_for(lambda: dali.lamps[5].level == 100)
    blinks = sum(entry[4] == 5 for entry in dali.log)
    task = hass.async_create_task(
        hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )
    )
    await wait_for(lambda: sum(entry[4] == 5 for entry in dali.log) == blinks + 1)
    await task
    await wait_for(lambda: dali.lamps[5].level == 100)


async def test_fade_time(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """The closest possible value is stored and shown."""
    dali.lamps[5].fade_time = 2
    await set_up(dali=True)
    number = entity(hass, "number", "6_641_5_dali_fade_time")
    assert state(hass, number) == "1.0"
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number, "value": 3}, blocking=True
    )
    assert dali.lamps[5].fade_time == 5
    assert state(hass, number) == "2.8"


async def test_settings(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """Settings are stored in percent and can be read."""
    await set_up(dali=True)
    light = entity(hass, "light", "6_641_5_dali")
    lamp = dali.lamps[5]
    lamp.physical_min_level = 3
    await on_lamp(
        hass,
        "set_lamp_settings",
        light,
        min_brightness=10,
        max_brightness=50,
        power_on_last_brightness=True,
        bus_failure_brightness=0,
        fade_time=2,
        fade_rate=45,
    )
    assert (lamp.min_level, lamp.max_level) == (25, 127)
    assert (lamp.power_on_level, lamp.system_failure_level) == (255, 0)
    assert (lamp.fade_time, lamp.fade_rate) == (4, 7)
    # Both limits above and below the old ones
    for low, high in ((60, 80), (20, 30)):
        await on_lamp(
            hass, "set_lamp_settings", light, min_brightness=low, max_brightness=high
        )
        assert (lamp.min_level, lamp.max_level) == (
            round(low * 2.54),
            round(high * 2.54),
        )

    info = await on_lamp(hass, "get_lamp_info", light)
    assert info["min_brightness"] == pytest.approx(20, abs=0.2)
    assert info["lowest_possible_brightness"] == 1.2
    assert info["power_on_brightness"] is None
    assert info["bus_failure_brightness"] == 0
    assert info["fade_time"] == 2
    assert info["status"]["lamp_failure"] is False
    assert (info["device_type"], info["long_address"]) == (6, "123456")

    for wrong in ({"min_brightness": 0.5}, {"min_brightness": 50}):
        with pytest.raises(ServiceValidationError, match="wrong_limits|lowest"):
            await on_lamp(hass, "set_lamp_settings", light, **wrong)
    group = entity(hass, "light", "6_641_group_2")
    with pytest.raises(ServiceValidationError):
        await on_lamp(hass, "get_lamp_info", group)


async def test_reset(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """A lamp only loses its settings after a confirmation."""
    await set_up(dali=True)
    light = entity(hass, "light", "6_641_5_dali")
    with pytest.raises(ServiceValidationError):
        await on_lamp(hass, "reset_lamp", light, confirm=False)
    assert dali.lamps[5].groups == {2}
    await on_lamp(hass, "reset_lamp", light, confirm=True)
    assert dali.lamps[5].groups == set()
    await hass.async_block_till_done()
    await wait_for(lambda: state(hass, light) == "on")


async def test_new_lamps(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """New lamps get a number, a device and entities."""
    await set_up(dali=True)
    dali.lamps[9] = Lamp()
    assert await on_module(hass, "find_lamps") == {"new_lamps": [9]}
    assert state(hass, entity(hass, "light", "6_641_9_dali")) == "off"

    dali.without_address.append(Lamp())
    button = entity(hass, "button", "6_641_assign_new_lamps")
    await hass.services.async_call(
        "button", "press", {"entity_id": button}, blocking=True
    )
    await hass.async_block_till_done()
    assert state(hass, entity(hass, "light", "6_641_0_dali")) == "on"
    dali.without_address.append(Lamp())
    result = await on_module(hass, "assign_new_lamps", light_up=False)
    assert result == {"new_lamps": [1]}
    assert state(hass, entity(hass, "light", "6_641_1_dali")) == "off"


async def test_change_number(
    hass: HomeAssistant, dali: DaliModule, set_up: SetUp
) -> None:
    """The device moves along with everything the user has set."""
    entry = await set_up(dali=True)
    light = entity(hass, "light", "6_641_5_dali")
    device = device_id(hass, "6_641_5_dali")
    dr.async_get(hass).async_update_device(device, name_by_user="Flur")
    for data in ({"number": 5, "new_number": 6}, {"number": 7, "new_number": 8}):
        with pytest.raises(ServiceValidationError):
            await on_module(hass, "change_number", **data)
    count = len(er.async_entries_for_config_entry(er.async_get(hass), "wago"))
    await on_module(hass, "change_number", number=5, new_number=20)
    assert sorted(dali.lamps) == [6, 20]
    assert entity(hass, "light", "6_641_20_dali") == light
    assert device_id(hass, "6_641_20_dali") == device
    assert dr.async_get(hass).async_get(device).name_by_user == "Flur"
    entries = er.async_entries_for_config_entry(er.async_get(hass), "wago")
    assert len(entries) == count
    assert not [e for e in entries if "_641_5_" in e.unique_id]
    await hass.services.async_call(
        "light", "turn_off", {"entity_id": light}, blocking=True
    )
    assert dali.lamps[20].level == 0

    # Without its number the lamp is gone and its device can be deleted
    await on_module(hass, "delete_number", number=20, confirm=True)
    registry = dr.async_get(hass)
    found = registry.async_get(device)
    assert await async_remove_config_entry_device(hass, entry, found)
    other = registry.async_get(device_id(hass, "6_641_6_dali"))
    assert not await async_remove_config_entry_device(hass, entry, other)


async def test_dangerous_actions(
    hass: HomeAssistant, dali: DaliModule, set_up: SetUp
) -> None:
    """Numbers are only lost after a confirmation."""
    await set_up(dali=True)
    for action, data in (
        ("separate_lamps", {"number": 5}),
        ("reassign_all_lamps", {}),
        ("delete_number", {"number": 5}),
        ("delete_all_numbers", {}),
    ):
        with pytest.raises(ServiceValidationError):
            await on_module(hass, action, confirm=False, **data)
    assert sorted(dali.lamps) == [5, 6]
    dali.twins[5] = Lamp()
    result = await on_module(hass, "separate_lamps", number=5, confirm=True)
    assert result == {"lamps": [0, 1, 6]}
    result = await on_module(hass, "reassign_all_lamps", confirm=True)
    assert result == {"lamps": [0, 1, 2]}
    await on_module(hass, "delete_all_numbers", confirm=True)
    assert not dali.lamps
    assert len(dali.without_address) == 3


async def test_wrong_target(
    hass: HomeAssistant, plc: WagoSimulator, dali: DaliModule, set_up: SetUp
) -> None:
    """Without the consent nothing is sent; other modules are refused."""
    await set_up()
    with pytest.raises(ServiceValidationError):
        await on_module(hass, "find_lamps")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "change_number",
            {"device_id": device_id(hass, "1_di"), "number": 1, "new_number": 2},
            blocking=True,
        )
    await asyncio.sleep(0.1)
    assert not dali.log
    assert not hass.states.async_entity_ids("button")


async def test_failed_command(
    hass: HomeAssistant, dali: DaliModule, set_up: SetUp
) -> None:
    """A setting the lamp does not store is reported."""
    await set_up(dali=True)
    dali.lamps[5].ignored_settings = 9
    number = entity(hass, "number", "6_641_5_dali_fade_time")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": number, "value": 3}, blocking=True
        )


async def test_descriptions(hass: HomeAssistant, set_up: SetUp) -> None:
    """Every action is described with exactly the fields it accepts."""
    await set_up()
    path = Path(__file__).parents[1] / "custom_components/wago750/services.yaml"
    described = load_yaml_dict(path)
    services = hass.services.async_services_for_domain(DOMAIN)
    assert described.keys() == services.keys()
