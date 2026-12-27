"""Test the download and upload of the configuration."""

from typing import Any
from unittest.mock import patch

from core.dali_simulator import DaliModule
from core.simulator import WagoSimulator
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator
import yaml

from custom_components.wago750.const import DOMAIN
from custom_components.wago750.transfer import TransferError, async_export, parse
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import SetUp

CONFIG = """
version: 1
name: Keller
options:
  buttons: [1:0, 1:2]
  immediate: [1:2]
  dali: true
  learn_from: 09:30:00
readings:
  - {name: Außen, channel: 3:0, quantity: temperature, signal: step, factor: 0.1}
  - {name: Druck, channel: 3:1, quantity: pressure, signal: full, low: 0, high: 10}
  - {name: Wasser, channel: 5:0, quantity: water, signal: step, factor: 1}
dimmers:
  - {name: Vincent, channel: 4:1, minimum: 4000, maximum: 28000, curve: 30}
shutters:
  - {name: Küche, up: 2:0, down: 2:1, up_time: 20.5, down_time: 19, contact: binary_sensor.door}
  - {name: Bad, up: 2:3, down: 2:2}
groups:
  - {name: Flur, module: 6, number: 2, lamps: [5, 6]}
scenes:
  - {name: Abend, module: 6, number: 3, levels: {5: 80, 6: 0}}
"""


async def _upload(hass: HomeAssistant, entry: MockConfigEntry, text: str) -> Any:
    """Upload a file in the dialog."""
    options = hass.config_entries.options
    flow = await options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.MENU
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "upload"})
    if flow["type"] is FlowResultType.ABORT:
        return flow
    with patch(
        "custom_components.wago750.config_flow._read_upload",
        return_value=text.encode(),
    ):
        return await options.async_configure(flow["flow_id"], {"file": "0" * 32})


async def _confirm(hass: HomeAssistant, flow: Any, **data: Any) -> Any:
    """Accept the changes."""
    assert flow["step_id"] == "confirm", flow
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], data)
    await hass.async_block_till_done()
    return flow


def _names(entry: MockConfigEntry) -> dict[str, str]:
    """Return the ids of the subentries by their name."""
    return {s.title: s.subentry_id for s in entry.subentries.values()}


async def test_round_trip(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """Everything is imported into an empty entry with one reload, and exported equally."""
    entry = await set_up()
    flow = await _upload(hass, entry, CONFIG)
    placeholders = flow["description_placeholders"]
    assert placeholders["added"].startswith("Außen, Druck, Wasser, Vincent, Küche")
    assert placeholders["changed"] == "Keller"
    assert placeholders["removed"] == placeholders["written"] == "–"
    assert not entry.subentries
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        flow = await _confirm(hass, flow, dali=True)
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert reload.call_count == 1
    assert entry.state is ConfigEntryState.LOADED
    assert entry.title == "Keller"
    for entity in ("cover.kuche", "light.vincent", "sensor.wasser", "light.flur"):
        assert hass.states.get(entity), entity

    text = await async_export(hass, entry)
    exported = yaml.safe_load(text)
    wanted = parse(CONFIG.encode())
    for section in ("readings", "dimmers", "shutters", "groups", "scenes"):
        assert exported[section] == wanted[section]
    assert exported["options"].items() >= wanted["options"].items()
    assert exported["modules"][3] == {"type": "459", "size": 4}
    assert "4000.0" not in text
    # The same file again changes nothing
    flow = await _upload(hass, entry, text)
    assert flow["reason"] == "no_changes"


async def test_dali_needs_consent(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """Without the consent DALI stays off, and the rest is imported."""
    entry = await set_up()
    flow = await _upload(hass, entry, CONFIG)
    await _confirm(hass, flow, dali=False)
    assert entry.options["dali"] is False
    assert entry.options["buttons"] == ["1:0", "1:2"]
    assert len(entry.subentries) == 8
    # Without DALI the content is not known, so it is left out instead of empty
    exported = yaml.safe_load(await async_export(hass, entry))
    assert exported["groups"] == [{"name": "Flur", "module": 6, "number": 2}]


async def test_changes(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """Known entries keep their ids; lamps are written; missing sections are kept."""
    entry = await set_up(dali=True)
    await _confirm(hass, await _upload(hass, entry, CONFIG))
    ids = _names(entry)
    registry = er.async_get(hass)
    old = {e.unique_id: e.entity_id for e in registry.entities.values()}
    flow = await _upload(
        hass,
        entry,
        """
version: 1
readings:
  - {name: Garten, channel: 3:0, quantity: temperature, signal: step, factor: 0.1}
  - {name: Druck, channel: 3:2, quantity: pressure, signal: full, low: 0, high: 10}
groups:
  - {name: Diele, module: 6, number: 4, lamps: [6]}
scenes:
  - {name: Abend, module: 6, number: 3, levels: {5: 120}}
""",
    )
    shown = flow["description_placeholders"]
    assert shown["added"] == "Diele"
    assert shown["changed"] == "Garten, Druck"
    assert shown["removed"] == "Wasser, Flur"
    assert shown["written"] == "Diele, Abend"
    await _confirm(hass, flow)
    new = _names(entry)
    assert new["Garten"] == ids["Außen"]
    assert new["Druck"] == ids["Druck"]
    assert new["Küche"] == ids["Küche"]
    assert "Wasser" not in new
    assert dali.lamps[5].groups == set()
    assert dali.lamps[6].groups == {4}
    assert dali.lamps[5].scenes[3] == 120
    assert dali.lamps[6].scenes[3] == 255
    still = {e.unique_id: e.entity_id for e in registry.entities.values()}
    key = next(u for u in old if ids["Küche"] in u)
    assert still[key] == old[key]


async def test_names(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """Names of channels are imported, exported and reset; existing ids are kept."""
    entry = await set_up(options={"types": {"2:3": "unused"}})
    registry = dr.async_get(hass)
    old_id = "binary_sensor.module_1_di_input_0"
    assert hass.states.get(old_id)
    text = """
version: 1
options:
  buttons: [1:1]
  types: {2:3: light}
names:
  1:0: Fenster Bad
  1:1: Taster Flur
  2:3: Licht Keller
"""
    flow = await _upload(hass, entry, text)
    shown = flow["description_placeholders"]
    assert shown["names"] == "Fenster Bad, Taster Flur, Licht Keller"
    assert not any(
        d.name_by_user for d in dr.async_entries_for_config_entry(registry, "wago")
    )
    await _confirm(hass, flow)
    assert hass.states.get(old_id).name == "Fenster Bad"
    # New entities get their id from the name, also if the channel was not used before
    assert hass.states.get("light.licht_keller").name == "Licht Keller"
    assert any(
        e.startswith("event.taster_flur") for e in hass.states.async_entity_ids()
    )
    exported = yaml.safe_load(await async_export(hass, entry))
    assert exported["names"] == parse(text.encode())["names"]
    assert (await _upload(hass, entry, text))["reason"] == "no_changes"

    # Without the section everything stays, names alone need no reload
    assert (await _upload(hass, entry, "version: 1"))["reason"] == "no_changes"
    flow = await _upload(
        hass, entry, "{version: 1, names: {1:0: Fenster, 1:1: Taster Flur}}"
    )
    shown = flow["description_placeholders"]
    assert shown["names"] == "Fenster Bad → Fenster, Licht Keller → –"
    with patch.object(hass.config_entries, "async_reload") as reload:
        await _confirm(hass, flow)
    assert not reload.called
    assert hass.states.get(old_id).name == "Fenster"
    assert hass.states.get("light.licht_keller").name != "Licht Keller"


async def test_name_after_reading(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """A channel gets a name when its reading is removed, and loses it with a new one."""
    entry = await set_up()
    await _confirm(hass, await _upload(hass, entry, CONFIG), dali=False)
    text = "{version: 1, names: {3:0: Reserve}, readings: []}"
    await _confirm(hass, await _upload(hass, entry, text))
    assert "Reserve" in [state.name for state in hass.states.async_all("sensor")]
    flow = await _upload(
        hass,
        entry,
        "{version: 1, names: {}, readings: [{name: A, channel: 3:0, quantity: other,"
        " signal: step, factor: 1}]}",
    )
    assert flow["description_placeholders"]["names"] == "–"
    await _confirm(hass, flow)
    exported = yaml.safe_load(await async_export(hass, entry))
    assert exported["names"] == {}


async def test_lamp_error(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """If a lamp does not store it, Home Assistant stays unchanged as well."""
    entry = await set_up(dali=True)
    flow = await _upload(
        hass,
        entry,
        "{version: 1, groups: [{name: A, module: 6, number: 4, lamps: [5]}]}",
    )
    lamp = dali.lamps.pop(5)
    flow = await _confirm(hass, flow)
    assert flow["errors"] == {"base": "not_stored"}
    assert flow["description_placeholders"]["error"].startswith("A: ")
    assert not entry.subentries
    dali.lamps[5] = lamp


@pytest.mark.parametrize(
    ("text", "key", "where"),
    [
        ("a: [", "file_not_yaml", ""),
        ("version: 1\nshutters: []\nshutters: []", "file_not_yaml", ""),
        ("version: 1\nname: !include /etc/passwd", "file_not_yaml", ""),
        ("hello", "file_other", ""),
        ("version: 2", "file_version", ""),
        ("{version: 1, foo: 1}", "file_invalid", "foo"),
        (
            "{version: 1, scenes: [{name: A, module: 6, number: 16}]}",
            "file_invalid",
            "scenes → 1 → number",
        ),
        ("{version: 1, modules: {3: {type: 461, size: 2}}}", "file_modules", "3"),
        ("{version: 1, options: {buttons: [2:0]}}", "file_channel", "options: buttons"),
        ("{version: 1, options: {immediate: [1:0]}}", "no_button", ""),
        ("{version: 1, names: {1:0: ''}}", "file_invalid", "names → 1:0"),
        ("{version: 1, names: {1:9: A}}", "file_channel", "names"),
        (
            "{version: 1, names: {1:0: A}, options: {types: {1:0: unused}}}",
            "file_name",
            "names",
        ),
        (
            "{version: 1, names: {2:1: A}, shutters: [{name: B, up: 2:0, down: 2:1}]}",
            "file_name",
            "names",
        ),
        ("{version: 1, options: {auto_learn: true}}", "no_person", ""),
        (
            "{version: 1, shutters: [{name: A, up: 2:0, down: 2:0}]}",
            "file_used_twice",
            "shutters: A",
        ),
        (
            "{version: 1, shutters: [{name: A, up: 2:0, down: 2:1, up_time: 9}]}",
            "file_combination",
            "shutters: A",
        ),
        (
            "{version: 1, dimmers: [{name: A, channel: 4:0, minimum: 9, maximum: 9, curve: 1}]}",
            "file_combination",
            "dimmers: A",
        ),
        (
            "{version: 1, readings: [{name: A, channel: 3:0, quantity: water, signal: step, factor: 1}]}",
            "file_combination",
            "readings: A",
        ),
        (
            "{version: 1, readings: [{name: A, channel: 3:0, quantity: other, signal: step}]}",
            "file_combination",
            "readings: A",
        ),
        (
            "{version: 1, groups: [{name: A, module: 5, number: 1}]}",
            "file_channel",
            "groups: A",
        ),
        (
            "{version: 1, groups: [{name: A, module: 6, number: 1, lamps: [9]}]}",
            "file_lamp",
            "groups: A",
        ),
    ],
)
async def test_refused(
    hass: HomeAssistant,
    plc: WagoSimulator,
    set_up: SetUp,
    dali: DaliModule,
    text: str,
    key: str,
    where: str,
) -> None:
    """A wrong file changes nothing and the message tells the place."""
    entry = await set_up(dali=True)
    flow = await _upload(hass, entry, text)
    assert flow["errors"] == {"base": key}
    assert flow["description_placeholders"]["where"] == where
    assert not entry.subentries


def test_too_large() -> None:
    """Huge files are not even read."""
    with pytest.raises(TransferError):
        parse(b" " * (1024 * 1024 + 1))


async def test_download(
    hass: HomeAssistant,
    plc: WagoSimulator,
    set_up: SetUp,
    hass_client: ClientSessionGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    """The link works without a header, but nothing else does; no connection is needed."""
    entry = await set_up(modules=[{"type": "352", "size": 0}])
    assert entry.state is ConfigEntryState.SETUP_ERROR
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data={
                "channel": "4:0",
                "module": 4,
                "minimum": 1.0,
                "maximum": 2.0,
                "curve": 1.5,
            },
            subentry_type="dimmer",
            title="Ü: 1",
            unique_id=None,
        ),
    )
    options = hass.config_entries.options
    flow = await options.async_init(entry.entry_id)
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "download"})
    url = flow["description_placeholders"]["link"].split('"')[1]
    client = await hass_client()
    path = f"/api/{DOMAIN}/config/{entry.entry_id}"
    response = await client.get(path)
    assert response.status == 200
    assert response.headers["Content-Disposition"].startswith(
        'attachment; filename="wago_'
    )
    data = yaml.safe_load(await response.text())
    # Not known without a connection, so an import must not reset them
    assert "names" not in data
    assert data["dimmers"] == [
        {"name": "Ü: 1", "channel": "4:0", "minimum": 1, "maximum": 2, "curve": 1.5}
    ]
    assert (await client.get(f"/api/{DOMAIN}/config/other")).status == 404

    stranger = await hass_client_no_auth()
    assert (await stranger.get(path)).status == 401
    header = {"Authorization": f"Bearer {hass_read_only_access_token}"}
    assert (await stranger.get(path, headers=header)).status == 401
    assert "authSig=" in url

    flow = await _upload(hass, entry, CONFIG)
    assert flow["reason"] == "not_loaded"
