"""Test the setup in the user interface."""

from core.simulator import DI4, WagoSimulator

from custom_components.wago750.const import (
    CONF_BUTTONS,
    CONF_DALI,
    CONF_IMMEDIATE,
    CONF_INVERTED,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from .conftest import STORED_MODULES, SetUp

WRITE_FUNCTIONS = (5, 6, 15, 16)


async def test_add(hass: HomeAssistant, plc: WagoSimulator) -> None:
    """A failed attempt can be repeated; the modules are stored; nothing is written."""
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.FORM
    address = {"host": "127.0.0.1", "port": plc.port}
    await plc.stop()
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], address)
    assert flow["errors"] == {"base": "cannot_connect"}
    await plc.start()
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], address)
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert flow["data"] == {**address, "modules": STORED_MODULES}
    await hass.async_block_till_done()
    assert flow["result"].state is ConfigEntryState.LOADED
    assert not [r for r in plc.requests if r[0] in WRITE_FUNCTIONS]

    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data=address
    )
    assert flow["type"] is FlowResultType.ABORT
    assert flow["reason"] == "already_configured"
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_options(hass: HomeAssistant, set_up: SetUp) -> None:
    """An input becomes a button and its binary sensor disappears."""
    entry = await set_up()
    registry = er.async_get(hass)
    unique_id = "wago_1_di_2_digital_in"
    assert registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"next_step_id": "settings"}
    )
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {CONF_BUTTONS: ["1:2"], CONF_IMMEDIATE: ["1:3"], CONF_DALI: False},
    )
    assert flow["errors"] == {CONF_IMMEDIATE: "no_button"}
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {
            CONF_BUTTONS: ["1:2"],
            CONF_IMMEDIATE: ["1:2"],
            CONF_INVERTED: ["1:3"],
            CONF_DALI: False,
        },
    )
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert registry.async_get_entity_id("event", DOMAIN, unique_id)
    assert not registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)


async def test_changed_modules(hass: HomeAssistant, set_up: SetUp) -> None:
    """Other modules are only used after they have been accepted."""
    entry = await set_up(modules=STORED_MODULES[:-1])
    assert entry.state is ConfigEntryState.SETUP_ERROR
    async with WagoSimulator.with_modules(DI4) as other:
        flow = await entry.start_reconfigure_flow(hass)
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"host": "127.0.0.1", "port": other.port}
        )
        assert flow["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert entry.data["modules"] == STORED_MODULES[:2]
        await hass.config_entries.async_unload(entry.entry_id)
