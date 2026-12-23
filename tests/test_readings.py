"""Test readings with units."""

from typing import Any

from core.simulator import WagoSimulator
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wago750.const import DOMAIN
from custom_components.wago750.readings import convert
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from .conftest import SetUp
from .test_entities import wait_for

WRITE_FUNCTIONS = (5, 6, 15, 16)


async def add(
    hass: HomeAssistant, entry: MockConfigEntry, first: dict[str, Any], **scale: float
) -> dict[str, Any]:
    """Go through both steps of the dialog."""
    flows = hass.config_entries.subentries
    flow = await flows.async_init(
        (entry.entry_id, "reading"), context={"source": SOURCE_USER}
    )
    flow = await flows.async_configure(flow["flow_id"], first)
    if scale:
        assert not flow["errors"], flow["errors"]
        flow = await flows.async_configure(flow["flow_id"], scale)
        await hass.async_block_till_done()
    return flow


def reading(name: str, channel: str, quantity: str, signal: str) -> dict[str, str]:
    """Return the input of the first step."""
    return {"name": name, "channel": channel, "quantity": quantity, "signal": signal}


@pytest.mark.parametrize(
    ("raw", "data", "expected"),
    [
        (2150, {"signal": "step", "factor": 0.01}, 21.5),
        (-512, {"signal": "step", "factor": 0.01}, -5.12),
        # The formulas used in OpenHAB so far, apart from its offset of 0.007
        (32760, {"signal": "full", "low": 0, "high": 50}, 50),
        (16380, {"signal": "full", "low": 0, "high": 100}, 50),
        (6552, {"signal": "live_zero", "low": 0, "high": 80}, 0),
        (9828, {"signal": "live_zero", "low": 0, "high": 80}, (9828 / 1638 - 4) * 5),
        (32760, {"signal": "live_zero", "low": 0, "high": 80}, 80),
        (0, {"signal": "live_zero", "low": 0, "high": 80}, None),
    ],
)
def test_convert(raw: int, data: dict[str, Any], expected: float | None) -> None:
    """Numbers of the modules become values."""
    assert convert(raw, data) == expected


def test_convert_counter() -> None:
    """A counter running backwards from 0 gives rising values."""
    data = {"signal": "step", "factor": -0.5}
    assert convert(0xFFFFFFFE, data, counter=True) == 1
    data["factor"] = 0.5
    assert convert(0xFFFFFFFE, data, counter=True) == 0x7FFFFFFF


async def test_temperature(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp
) -> None:
    """A reading replaces the raw value until it is deleted; nothing is written."""
    plc.inputs[0] = 2150
    entry = await set_up()
    registry = er.async_get(hass)
    raw = ("sensor", DOMAIN, "wago_3_459_0_int16_in")
    assert registry.async_get_entity_id(*raw)
    flow = await add(
        hass, entry, reading("Bad", "3:0", "temperature", "step"), factor=0.01
    )
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert not registry.async_get_entity_id(*raw)
    state = hass.states.get("sensor.bad")
    assert (state.state, state.name) == ("21.5", "Bad")
    assert state.attributes["unit_of_measurement"] == "°C"
    assert state.attributes["device_class"] == "temperature"
    assert state.attributes["state_class"] == "measurement"
    plc.inputs[0] = 0x10000 - 100
    await wait_for(lambda: hass.states.get("sensor.bad").state == "-1.0")

    (subentry_id,) = entry.subentries
    flows = hass.config_entries.subentries
    flow = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    # The channel in use can be kept
    flow = await flows.async_configure(
        flow["flow_id"], reading("Bad oben", "3:0", "humidity", "full")
    )
    assert flow["step_id"] == "range"
    flow = await flows.async_configure(flow["flow_id"], {"low": 0, "high": 100})
    assert flow["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bad").attributes["unit_of_measurement"] == "%"

    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert registry.async_get_entity_id(*raw)
    assert hass.states.get("sensor.bad") is None
    assert not [r for r in plc.requests if r[0] in WRITE_FUNCTIONS]


async def test_water(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """A counter can be used in the energy dashboard."""
    plc.inputs[5] = 1234
    entry = await set_up()
    await add(hass, entry, reading("Kaltwasser", "5:0", "water", "step"), factor=10)
    state = hass.states.get("sensor.kaltwasser")
    assert float(state.state) == 12340
    assert state.attributes["unit_of_measurement"] == "L"
    assert state.attributes["state_class"] == "total_increasing"


async def test_errors(hass: HomeAssistant, set_up: SetUp) -> None:
    """Combinations that make no sense are explained."""
    entry = await set_up()
    for first, errors in (
        (reading(" ", "3:0", "temperature", "step"), {"name": "no_name"}),
        (reading("A", "3:0", "water", "step"), {"quantity": "needs_counter"}),
        (reading("A", "5:0", "temperature", "step"), {"quantity": "no_counter"}),
        (reading("A", "5:0", "water", "full"), {"signal": "counter_signal"}),
    ):
        assert (await add(hass, entry, first))["errors"] == errors
    first = reading("A", "3:0", "other", "step")
    assert (await add(hass, entry, first, factor=0))["errors"] == {"factor": "zero"}
    first = reading("A", "3:0", "other", "full")
    flow = await add(hass, entry, first, low=1, high=1)
    assert flow["errors"] == {"high": "same"}
    assert not entry.subentries
