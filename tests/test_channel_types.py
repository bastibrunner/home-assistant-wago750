"""Test the types of the channels and their devices."""

import asyncio
from unittest.mock import patch

from core.simulator import WagoSimulator
import pytest
import yaml

from custom_components.wago750.channel_types import KINDS, PLAIN_TYPES, TYPES
from custom_components.wago750.const import (
    CONF_BUTTONS,
    CONF_IMMEDIATE,
    CONF_INVERTED,
    CONF_TYPES,
    DOMAIN,
)
from custom_components.wago750.transfer import async_export, async_plan, parse
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .conftest import SetUp

INPUT = "1_di_2_digital_in"
OUTPUT = "2_do_1_digital_out"
ANALOG_IN = "3_459_1_int16_in"
ANALOG_OUT = "4_559_2_int16_out"
COUNTER = "5_404_0_counter_32bit"
WRITE_FUNCTIONS = (5, 6, 15, 16)


def _id(hass: HomeAssistant, platform: str, key: str) -> str | None:
    """Return the entity."""
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"wago_{key}")


def _platforms(hass: HomeAssistant, channel: str) -> list[str]:
    """Return the platforms with an entity that has the id of the channel."""
    return [
        entity.domain
        for entity in er.async_entries_for_config_entry(er.async_get(hass), "wago")
        if entity.unique_id == f"wago_{channel}"
    ]


def _device(hass: HomeAssistant, key: str) -> dr.DeviceEntry | None:
    """Return a device."""
    return dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"wago_{key}"), "wago"
    )


async def _choose(hass: HomeAssistant, channel: str, channel_type: str) -> None:
    """Choose a type at the module and wait for the reload."""
    entity_id = _id(hass, "select", f"{channel}_type")
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": channel_type},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == channel_type


async def test_digital(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """Every type creates its entity, and nothing is written by that."""
    entry = await set_up()
    module = _device(hass, "1_di")
    select = er.async_get(hass).async_get(_id(hass, "select", f"{INPUT}_type"))
    assert select.device_id == module.id
    for channel_type in TYPES["digital_input"]:
        await _choose(hass, INPUT, channel_type)
        if channel_type == "unused":
            assert not _platforms(hass, INPUT)
            assert _device(hass, INPUT) is None
            assert not _id(hass, "switch", f"{INPUT}_inverted")
            continue
        is_button = channel_type == "button"
        platform = "event" if is_button else "binary_sensor"
        assert _platforms(hass, INPUT) == [platform]
        assert bool(_id(hass, "switch", f"{INPUT}_double_tap")) == is_button
        state = hass.states.get(_id(hass, platform, INPUT))
        assert state.name == "Module 1 (DI) input 2"
        if channel_type not in ("switch", "button"):
            assert state.attributes["device_class"] == channel_type

    for channel_type, platform in {
        "outlet": "switch",
        "light": "light",
        "fan": "fan",
        "valve": "valve",
    }.items():
        await _choose(hass, OUTPUT, channel_type)
        assert _platforms(hass, OUTPUT) == [platform]
    assert not [r for r in plc.requests if r[0] in WRITE_FUNCTIONS]
    await _choose(hass, OUTPUT, "unused")
    assert not _platforms(hass, OUTPUT)
    await _choose(hass, OUTPUT, "switch")
    assert _platforms(hass, OUTPUT) == ["switch"]
    assert entry.options[CONF_TYPES] == {"1:2": "unused"}


@pytest.mark.parametrize(
    ("channel_type", "on", "off", "states"),
    [
        ("light", "turn_on", "turn_off", ("on", "off")),
        ("fan", "turn_on", "turn_off", ("on", "off")),
        ("valve", "open_valve", "close_valve", ("open", "closed")),
    ],
)
async def test_outputs(
    hass: HomeAssistant,
    plc: WagoSimulator,
    set_up: SetUp,
    channel_type: str,
    on: str,
    off: str,
    states: tuple[str, str],
) -> None:
    """Lights, fans and valves switch the output."""
    await set_up(options={CONF_TYPES: {"2:1": channel_type}})
    entity_id = _id(hass, channel_type, OUTPUT)
    for service, value, state in ((on, True, states[0]), (off, False, states[1])):
        await hass.services.async_call(
            channel_type, service, {"entity_id": entity_id}, blocking=True
        )
        assert plc.coils == [False, value, False, False]
        assert hass.states.get(entity_id).state == state


async def test_button(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """The options and the entities show the same; other inputs are not touched."""
    entry = await set_up(
        buttons=["1:1"], options={CONF_IMMEDIATE: ["1:1"], CONF_INVERTED: ["1:1"]}
    )
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        await _choose(hass, INPUT, "switch")
        assert reload.call_count == 0
        await _choose(hass, INPUT, "button")
        assert reload.call_count == 1
    assert entry.options[CONF_BUTTONS] == ["1:1", "1:2"]

    async def switch(key: str, service: str) -> None:
        entity_id = _id(hass, "switch", f"{INPUT}_{key}")
        await hass.services.async_call(
            "switch", service, {"entity_id": entity_id}, blocking=True
        )
        await hass.async_block_till_done()

    await switch("double_tap", "turn_off")
    assert entry.options[CONF_IMMEDIATE] == ["1:1", "1:2"]
    event = hass.states.get(_id(hass, "event", INPUT))
    assert "double_tap" not in event.attributes["event_types"]
    # An input that is no button must not stay in the list of those without double tap
    await _choose(hass, INPUT, "door")
    assert entry.options[CONF_BUTTONS] == entry.options[CONF_IMMEDIATE] == ["1:1"]
    await switch("inverted", "turn_on")
    assert entry.options[CONF_INVERTED] == ["1:1", "1:2"]
    sensor = _id(hass, "binary_sensor", INPUT)
    async with asyncio.timeout(2):
        while hass.states.get(sensor).state != "on":
            await asyncio.sleep(0.01)

    # The dialog of the options does not know the types and must keep them
    options = hass.config_entries.options
    flow = await options.async_init("wago")
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "settings"})
    await options.async_configure(flow["flow_id"], {CONF_BUTTONS: ["1:0"]})
    await hass.async_block_till_done()
    assert entry.options[CONF_TYPES] == {"1:2": "door"}
    assert hass.states.get(sensor).attributes["device_class"] == "door"


async def test_dimmer(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """A dimmer takes over name and room; one with own settings is protected."""
    entry = await set_up()
    room = ar.async_get(hass).async_create("Keller").id
    dr.async_get(hass).async_update_device(
        _device(hass, ANALOG_OUT).id, area_id=room, name_by_user="Vincent"
    )
    await _choose(hass, ANALOG_OUT, "dimmer")
    (subentry,) = entry.subentries.values()
    assert subentry.title == "Vincent"
    assert hass.states.get("light.keller_vincent").state == "off"
    assert _device(hass, subentry.subentry_id).area_id == room
    assert _device(hass, ANALOG_OUT) is None
    assert not _platforms(hass, ANALOG_OUT)

    with pytest.raises(ServiceValidationError):
        await _choose(hass, ANALOG_OUT, "number")
    hass.config_entries.async_update_subentry(
        entry, subentry, title="Module 4 (559) output 2"
    )
    await hass.async_block_till_done()
    await _choose(hass, ANALOG_OUT, "number")
    assert not entry.subentries
    assert hass.states.get("light.keller_vincent") is None
    assert _platforms(hass, ANALOG_OUT) == ["number"]

    await _choose(hass, ANALOG_OUT, "dimmer")
    (subentry,) = entry.subentries.values()
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, "minimum": 8000}
    )
    await hass.async_block_till_done()
    for channel_type in ("number", "unused"):
        with pytest.raises(ServiceValidationError):
            await _choose(hass, ANALOG_OUT, channel_type)
    assert entry.subentries


async def test_readings(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """Without a known conversion there is no wrong value but a hint."""
    plc.inputs[1] = 100
    plc.inputs[5] = 7
    entry = await set_up()
    issues = ir.async_get(hass)

    def state() -> str:
        (subentry,) = entry.subentries.values()
        return hass.states.get(_id(hass, "sensor", subentry.subentry_id)).state

    await _choose(hass, ANALOG_IN, "temperature")
    assert state() == "unknown"
    (subentry,) = entry.subentries.values()
    issue = (DOMAIN, f"no_scale_{subentry.subentry_id}")
    assert issues.async_get_issue(*issue)
    text = await async_export(hass, entry)
    plan = await async_plan(hass, entry, parse(text.encode()))
    assert not plan.add + plan.change + plan.remove
    # Same entry, so that a conversion is kept when only the type changes
    data = {**subentry.data, "signal": "full", "low": 0, "high": 32760}
    hass.config_entries.async_update_subentry(entry, subentry, data=data)
    await hass.async_block_till_done()
    assert not issues.async_get_issue(*issue)
    assert float(state()) == 100
    await _choose(hass, ANALOG_IN, "humidity")
    assert float(state()) == 100
    with pytest.raises(ServiceValidationError):
        await _choose(hass, ANALOG_IN, "raw")
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert _platforms(hass, ANALOG_IN) == ["sensor"]

    await _choose(hass, COUNTER, "other")
    assert float(state()) == 7
    await _choose(hass, COUNTER, "water")
    assert state() == "unknown"
    await _choose(hass, COUNTER, "raw")
    assert not entry.subentries
    assert not issues.issues


async def test_shutter(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """The relays of a shutter show that and can not be used for something else."""
    entry = await set_up(options={CONF_TYPES: {"2:1": "light"}})
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data={"up": "2:0", "down": "2:1", "module": 2},
            subentry_type="shutter",
            title="Tür",
            unique_id=None,
        ),
    )
    await hass.async_block_till_done()
    assert not _platforms(hass, OUTPUT)
    assert hass.states.get(_id(hass, "select", f"{OUTPUT}_type")).state == "shutter"
    with pytest.raises(ServiceValidationError):
        await _choose(hass, OUTPUT, "switch")


async def test_file(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """The types are part of the file and checked."""
    entry = await set_up(options={CONF_TYPES: {"1:2": "motion"}})
    exported = yaml.safe_load(await async_export(hass, entry))
    assert exported["options"]["types"] == {"1:2": "motion"}
    good = parse(b"{version: 1, options: {types: {1:3: window, 2:0: fan}}}")
    plan = await async_plan(hass, entry, good)
    assert plan.options[CONF_TYPES] == {"1:3": "window", "2:0": "fan"}
    for types, key in (
        ("{2:0: motion}", "file_invalid"),
        ("{1:0: button}", "file_invalid"),
        ("{9:0: motion}", "file_channel"),
    ):
        data = parse(f"{{version: 1, options: {{types: {types}}}}}".encode())
        with pytest.raises(Exception, match=key):
            await async_plan(hass, entry, data)


def test_lists() -> None:
    """All kinds are complete and no type is offered twice."""
    assert KINDS.keys() == PLAIN_TYPES.keys() == TYPES.keys()
    for types in TYPES.values():
        assert len(types) == len(set(types))


async def test_update(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """Entities of the module move to the new devices, with their id and room."""
    room = ar.async_get(hass).async_create("Keller").id
    devices, entities = dr.async_get(hass), er.async_get(hass)
    entry = await set_up()
    module = devices.async_get_device_by_identifier((DOMAIN, "wago_1_di"), "wago")
    assert module
    old = _id(hass, "binary_sensor", INPUT)
    assert hass.states.get(old).name == "Module 1 (DI) input 2"
    # As it was before
    await hass.config_entries.async_unload("wago")
    devices.async_update_device(module.id, area_id=room)
    entities.async_update_entity(
        old, new_entity_id="binary_sensor.own", device_id=module.id
    )
    identifier = (DOMAIN, "wago_1_di_2_digital_in")
    devices.async_remove_device(
        devices.async_get_device_by_identifier(identifier, "wago").id
    )
    await hass.config_entries.async_setup("wago")
    await hass.async_block_till_done()
    device = devices.async_get_device_by_identifier(identifier, "wago")
    assert entry.state is ConfigEntryState.LOADED
    assert entities.async_get("binary_sensor.own").device_id == device.id
    assert device.via_device_id == module.id
    assert device.area_id == room

    # Only the first time; afterwards it is up to the user
    devices.async_update_device(device.id, area_id=None)
    await hass.config_entries.async_reload("wago")
    await hass.async_block_till_done()
    assert devices.async_get(device.id).area_id is None
