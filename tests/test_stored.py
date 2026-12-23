"""Test creating, changing and deleting groups and scenes."""

from typing import Any

from core.dali_simulator import DaliModule, Lamp
from core.simulator import WagoSimulator
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wago750.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .conftest import SetUp
from .test_entities import wait_for


async def add(
    hass: HomeAssistant, entry: MockConfigEntry, kind: str, name: str, *lamps: int
) -> dict[str, Any]:
    """Go through the dialog."""
    flows = hass.config_entries.subentries
    flow = await flows.async_init(
        (entry.entry_id, kind), context={"source": SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.FORM
    data = {"name": name, "lamps": [f"6:{lamp}" for lamp in lamps]}
    result = await flows.async_configure(flow["flow_id"], data)
    await hass.async_block_till_done()
    return result


async def change(
    hass: HomeAssistant, entry: MockConfigEntry, subentry_id: str, **data: Any
) -> dict[str, Any]:
    """Go through the dialog for an existing one."""
    flow = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    flows = hass.config_entries.subentries
    result = await flows.async_configure(flow["flow_id"], data)
    await hass.async_block_till_done()
    return result


def entity_of(hass: HomeAssistant, subentry_id: str) -> str | None:
    """Return the only entity of a subentry."""
    found = [
        entity.entity_id
        for entity in er.async_get(hass).entities.values()
        if entity.config_subentry_id == subentry_id
    ]
    assert len(found) <= 1
    return found[0] if found else None


async def test_group(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """A group is stored in the lamps, can be changed and is removed again."""
    entry = await set_up(dali=True)
    assert (await add(hass, entry, "group", "Küche", 5))[
        "type"
    ] is FlowResultType.CREATE_ENTRY
    assert entry.state is ConfigEntryState.LOADED
    assert [lamp.groups for lamp in dali.lamps.values()] == [{0, 2}, {2}]
    (subentry_id,) = entry.subentries
    light = entity_of(hass, subentry_id)
    assert light == "light.kuche"
    assert hass.states.get(light).attributes["friendly_name"] == "Küche"
    device = dr.async_get(hass).async_get(er.async_get(hass).async_get(light).device_id)
    assert device.via_device_id is not None

    result = await change(hass, entry, subentry_id, name="Küche", lamps=["6:5", "6:6"])
    assert result["reason"] == "reconfigure_successful"
    assert [lamp.groups for lamp in dali.lamps.values()] == [{0, 2}, {0, 2}]
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": light, "brightness": 255}, blocking=True
    )
    assert [lamp.level for lamp in dali.lamps.values()] == [254, 254]

    await change(hass, entry, subentry_id, name="Essen", lamps=["6:6"])
    assert [lamp.groups for lamp in dali.lamps.values()] == [{2}, {0, 2}]
    assert hass.states.get(light).attributes["friendly_name"] == "Essen"

    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert [lamp.groups for lamp in dali.lamps.values()] == [{2}, {2}]
    assert hass.states.get(light) is None
    assert entry.state is ConfigEntryState.LOADED


async def test_scene(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """The present brightness is stored; a change keeps it unless told otherwise."""
    entry = await set_up(dali=True)
    lamp5, lamp6 = dali.lamps.values()
    assert (await add(hass, entry, "scene", "Abend", 5))[
        "type"
    ] is FlowResultType.CREATE_ENTRY
    assert (lamp5.scenes[0], lamp6.scenes[0]) == (100, 255)
    (subentry_id,) = entry.subentries
    await wait_for(lambda: entity_of(hass, subentry_id) is not None)
    scene = entity_of(hass, subentry_id)
    assert scene == "scene.abend"

    lamp5.level = 7
    await hass.services.async_call(
        "scene", "turn_on", {"entity_id": scene}, blocking=True
    )
    assert lamp5.level == 100
    lamp5.level = 30
    light = er.async_get(hass).async_get_entity_id("light", DOMAIN, "wago_6_641_5_dali")
    await wait_for(lambda: hass.states.get(light).attributes["brightness"] == 30)
    both = ["6:5", "6:6"]
    await change(hass, entry, subentry_id, name="Abend", lamps=both, update=False)
    assert (lamp5.scenes[0], lamp6.scenes[0]) == (100, 0)
    await change(hass, entry, subentry_id, name="Abend", lamps=both, update=True)
    assert (lamp5.scenes[0], lamp6.scenes[0]) == (30, 0)

    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert (lamp5.scenes[0], lamp6.scenes[0]) == (255, 255)
    assert lamp5.scenes[3] == 80


async def test_errors(hass: HomeAssistant, dali: DaliModule, set_up: SetUp) -> None:
    """Wrong input is explained and a failed attempt leaves nothing behind."""
    entry = await set_up(dali=True)
    assert (await add(hass, entry, "group", "Küche"))["errors"] == {"lamps": "no_lamps"}
    assert (await add(hass, entry, "group", " ", 5))["errors"] == {"name": "no_name"}
    dali.lamps[6].ignored_settings = 100
    result = await add(hass, entry, "group", "Küche", 5, 6)
    assert result["errors"] == {"base": "not_stored"}
    assert "Lamp 6" in result["description_placeholders"]["error"]
    assert dali.lamps[5].groups == {2}
    dali.lamps[5].groups = set(range(16))
    await hass.config_entries.async_reload(entry.entry_id)
    result = await add(hass, entry, "group", "Küche", 5)
    assert result["errors"] == {"base": "none_free"}
    assert not entry.subentries


@pytest.mark.parametrize("kind", ["group", "scene"])
async def test_deleted_by_others(
    hass: HomeAssistant, dali: DaliModule, set_up: SetUp, kind: str
) -> None:
    """The user is told, and storing it again solves the problem."""
    entry = await set_up(dali=True)
    await add(hass, entry, kind, "Küche", 5)
    (subentry_id,) = entry.subentries
    issue = (DOMAIN, f"not_stored_{subentry_id}")
    issues = ir.async_get(hass)
    assert issues.async_get_issue(*issue) is None
    dali.lamps[5].groups = set()
    dali.lamps[5].scenes = [255] * 16
    await hass.config_entries.async_reload(entry.entry_id)
    await wait_for(lambda: issues.async_get_issue(*issue) is not None)

    extra = {"update": False} if kind == "scene" else {}
    await change(hass, entry, subentry_id, name="Küche 2", lamps=["6:5"], **extra)
    await wait_for(lambda: issues.async_get_issue(*issue) is None)
    await wait_for(lambda: entity_of(hass, subentry_id) is not None)
    # The existing number is used again
    assert dali.lamps[5].groups == ({0} if kind == "group" else set())


async def test_dali_off(
    hass: HomeAssistant, dali: DaliModule, plc: WagoSimulator, set_up: SetUp
) -> None:
    """Without the consent nothing is created, and deleting sends nothing."""
    entry = await set_up(dali=True)
    await add(hass, entry, "group", "Küche", 5)
    (subentry_id,) = entry.subentries
    hass.config_entries.async_update_entry(
        entry, options={"buttons": [], "dali": False}
    )
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "group"), context={"source": SOURCE_USER}
    )
    assert result["reason"] == "dali_off"
    dali.log.clear()
    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert not dali.log
    assert dali.lamps[5].groups == {0, 2}


async def test_delete_several(
    hass: HomeAssistant, dali: DaliModule, set_up: SetUp
) -> None:
    """Groups deleted in quick succession are all removed from the lamps."""
    dali.lamps[7] = Lamp()
    entry = await set_up(dali=True)
    await add(hass, entry, "group", "A", 5, 7)
    await add(hass, entry, "group", "B", 6, 7)
    assert dali.lamps[7].groups == {0, 1}
    for subentry_id in list(entry.subentries):
        hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert dali.lamps[7].groups == set()
    assert entry.state is ConfigEntryState.LOADED
