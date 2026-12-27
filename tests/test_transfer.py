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
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .conftest import SetUp
from .test_dali_setup import device_id

CONFIG = """
version: 2
name: Keller
modules:
  1:
    type: DI
    size: 4
    channels:
      0: {name: Taster Flur, type: button}
      2: {type: button, double_tap: false, inverted: true}
      3: motion
  3:
    type: 459
    size: 4
    channels:
      0: {name: Außen, type: temperature, signal: step, factor: 0.1}
      1: {name: Druck, type: pressure, signal: full, low: 0, high: 10}
  4:
    type: 559
    size: 4
    channels:
      1: {name: Vincent, type: dimmer, minimum: 4000, maximum: 28000, curve: 30}
  5:
    type: 404
    size: 6
    channels:
      0: {name: Wasser, type: water, signal: step, factor: 1}
shutters:
  - {name: Küche, up: 2:0, down: 2:1, up_time: 20.5, down_time: 19, contact: binary_sensor.door}
  - {name: Bad, up: 2:3, down: 2:2}
learning:
  from: 09:30:00
dali:
  enabled: true
  groups:
    - {name: Flur, module: 6, number: 2, lamps: [5, 6]}
  scenes:
    - {name: Abend, module: 6, number: 3, levels: {5: 80, 6: 0}}
"""


def _modules(**channels: str) -> str:
    """Return a file with the channels of some modules, such as m1="0: button"."""
    sizes = {1: "DI, size: 4", 2: "DO, size: 4", 3: "459, size: 4"}
    sizes |= {4: "559, size: 4", 5: "404, size: 6", 6: "641, size: 6"}
    modules = ", ".join(
        f"{key[1:]}: {{type: {sizes[int(key[1:])]}, channels: {{{text}}}}}"
        for key, text in channels.items()
    )
    return f"{{version: 2, modules: {{{modules}}}}}"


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
    assert placeholders["added"] == (
        "Küche, Bad, Flur, Abend, Außen, Druck, Wasser, Vincent"
    )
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
    for section in ("shutters", "dali"):
        assert exported[section] == wanted[section]
    assert exported["learning"]["from"] == "09:30:00"
    assert exported["modules"].keys() == {1, 2, 3, 4, 5, 6}
    for index, module in exported["modules"].items():
        given = yaml.safe_load(CONFIG)["modules"].get(index, {"channels": {}})
        assert module["channels"] == given["channels"], index
    assert exported["modules"][3]["type"] == "459"
    # Each channel in a single line
    assert "      3: motion\n" in text
    assert "      0: {name: Taster Flur, type: button}\n" in text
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
    assert entry.options["immediate"] == entry.options["inverted"] == ["1:2"]
    assert len(entry.subentries) == 8
    # Without DALI the content is not known, so it is left out instead of empty
    exported = yaml.safe_load(await async_export(hass, entry))
    assert exported["dali"]["groups"] == [{"name": "Flur", "module": 6, "number": 2}]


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
version: 2
modules:
  3:
    type: 459
    size: 4
    channels:
      0: {name: Garten, type: temperature, signal: step, factor: 0.1}
      2: {name: Druck, type: pressure, signal: full, low: 0, high: 10}
  5: {type: 404, size: 6, channels: {}}
dali:
  groups:
    - {name: Diele, module: 6, number: 4, lamps: [6]}
  scenes:
    - {name: Abend, module: 6, number: 3, levels: {5: 120}}
""",
    )
    shown = flow["description_placeholders"]
    assert shown["added"] == "Diele"
    assert shown["changed"] == "Garten, Druck"
    assert shown["removed"] == "Flur, Wasser"
    assert shown["written"] == "Diele, Abend"
    await _confirm(hass, flow)
    new = _names(entry)
    assert new["Garten"] == ids["Außen"]
    assert new["Druck"] == ids["Druck"]
    assert new["Küche"] == ids["Küche"]
    assert "Wasser" not in new
    assert new["Vincent"] == ids["Vincent"]  # its module is not in the file
    assert entry.options["buttons"] == ["1:0", "1:2"]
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
    text = _modules(
        m1="0: {name: Fenster Bad}, 1: {name: Taster Flur, type: button}",
        m2="3: {name: Licht Keller, type: light}",
    )
    flow = await _upload(hass, entry, text)
    shown = flow["description_placeholders"]
    assert shown["channels"] == (
        "1:0 Fenster Bad, 1:1 Taster Flur (type: button), 2:3 Licht Keller (type: light)"
    )
    assert shown["options"] == "–"
    devices = dr.async_entries_for_config_entry(registry, "wago")
    assert not any(d.name_by_user for d in devices)
    await _confirm(hass, flow)
    assert hass.states.get(old_id).name == "Fenster Bad"
    # New entities get their id from the name, also if the channel was not used before
    assert hass.states.get("light.licht_keller").name == "Licht Keller"
    assert any(
        e.startswith("event.taster_flur") for e in hass.states.async_entity_ids()
    )
    exported = yaml.safe_load(await async_export(hass, entry))
    assert exported["modules"][1]["channels"] == {
        0: {"name": "Fenster Bad"},
        1: {"name": "Taster Flur", "type": "button"},
    }
    assert (await _upload(hass, entry, text))["reason"] == "no_changes"
    # The names are also known without a connection
    await hass.config_entries.async_unload(entry.entry_id)
    assert yaml.safe_load(await async_export(hass, entry)) == exported
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Modules without channels stay as they are, names alone need no reload
    for same in ("version: 2", "{version: 2, modules: {1: {type: DI, size: 4}}}"):
        assert (await _upload(hass, entry, same))["reason"] == "no_changes"
    text = _modules(m1="0: {name: Fenster}, 1: {type: button}")
    flow = await _upload(hass, entry, text)
    shown = flow["description_placeholders"]
    assert shown["channels"] == "1:0 Fenster Bad → Fenster, 1:1 Taster Flur → –"
    with patch.object(hass.config_entries, "async_reload") as reload:
        await _confirm(hass, flow)
    assert not reload.called
    assert hass.states.get(old_id).name == "Fenster"
    assert hass.states.get("light.licht_keller").name == "Licht Keller"

    # A channel that is missing in the list is reset
    flow = await _upload(hass, entry, _modules(m1="0: {name: Fenster}", m2=""))
    shown = flow["description_placeholders"]
    assert shown["channels"] == "1:1 (–), 2:3 Licht Keller → – (–)"
    await _confirm(hass, flow)
    assert entry.options["buttons"] == []
    assert entry.options["types"] == {}


async def test_areas(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """Areas are found by name or alias, created, exported and only removed on demand."""
    entry = await set_up(options={"types": {"2:3": "unused"}})
    areas = ar.async_get(hass)
    room = areas.async_create("Wohnzimmer", aliases={"Stube"}).id
    text = (
        _modules(
            m1="0: {name: Taster, area: wohnzimmer, type: button}, 1: {area: Bad}",
            m2="3: {name: Licht, area: Stube, type: light}",
            m3="0: {name: Wärme, area: bad, type: other, signal: step, factor: 1}",
        )[:-1]
        + ", shutters: [{name: Rollo, area: Bad, up: 2:0, down: 2:1}],"
        " dali: {groups: [{name: Gruppe, area: Wohnzimmer, module: 6, number: 1}]}}"
    )
    flow = await _upload(hass, entry, text)
    shown = flow["description_placeholders"]
    assert shown["new_areas"] == "Bad"
    assert shown["areas"] == (
        "\n- Bad: Rollo, 1:1, Wärme\n- Wohnzimmer: Gruppe, Taster, Licht"
    )
    assert len(areas.areas) == 1
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        await _confirm(hass, flow)
    assert reload.call_count == 1
    bath = areas.async_get_area_by_name("Bad").id
    assert len(areas.areas) == 2
    registry = dr.async_get(hass)

    def area(name: str) -> str | None:
        devices = dr.async_entries_for_config_entry(registry, "wago")
        (device,) = (d for d in devices if name in (d.name_by_user, d.name))
        return device.area_id

    assert area("Taster") == area("Licht") == area("Gruppe") == room
    assert area("Wärme") == area("Rollo") == bath

    exported = await async_export(hass, entry)
    data = yaml.safe_load(exported)
    assert data["modules"][1]["channels"] == {
        0: {"name": "Taster", "area": "Wohnzimmer", "type": "button"},
        1: {"area": "Bad"},
    }
    assert list(data["modules"][3]["channels"][0])[:3] == ["name", "area", "type"]
    assert data["shutters"][0]["area"] == "Bad"
    assert data["dali"]["groups"][0]["area"] == "Wohnzimmer"
    for same in (text, exported):
        assert (await _upload(hass, entry, same))["reason"] == "no_changes"

    # Without the field the area stays, only null removes it; no reload is needed
    text = _modules(
        m1="0: {name: Taster, type: button}, 1: {area: null}",
        m3="0: {name: Wärme, area: null, type: other, signal: step, factor: 1}",
    )
    flow = await _upload(hass, entry, text)
    assert flow["description_placeholders"]["areas"] == "\n- –: 1:1, Wärme"
    with patch.object(hass.config_entries, "async_reload") as reload:
        await _confirm(hass, flow)
    assert not reload.called
    assert area("Taster") == room
    assert area("Wärme") is None
    assert (await _upload(hass, entry, text))["reason"] == "no_changes"


async def test_name_after_reading(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """A channel gets a name when its reading is removed, and loses it with a new one."""
    entry = await set_up()
    await _confirm(hass, await _upload(hass, entry, CONFIG), dali=False)
    await _confirm(hass, await _upload(hass, entry, _modules(m3="0: {name: Reserve}")))
    assert "Reserve" in [state.name for state in hass.states.async_all("sensor")]
    text = _modules(m3="0: {name: A, type: other, signal: step, factor: 1}")
    flow = await _upload(hass, entry, text)
    assert flow["description_placeholders"]["channels"] == "–"
    assert flow["description_placeholders"]["added"] == "A"
    await _confirm(hass, flow)
    assert (await _upload(hass, entry, text))["reason"] == "no_changes"


async def test_hidden_types(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """What was exported is never a change, whatever the options contain."""
    entry = await set_up(
        buttons=["1:2", "1:0"],
        dali=True,
        options={
            "types": {"1:0": "door", "2:0": "light", "3:0": "unused", "2:2": "fan"}
        },
    )
    dr.async_get(hass).async_update_device(
        device_id(hass, "6_641_5_dali"), name_by_user="Lampe"
    )
    for kind, data in (
        ("shutter", {"up": "2:0", "down": "2:1", "module": 2}),
        ("reading", {"channel": "3:0", "module": 3, "quantity": "temperature"}),
    ):
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(data=data, subentry_type=kind, title=kind, unique_id=None),
        )
        await hass.async_block_till_done()
    text = await async_export(hass, entry)
    channels = {k: m["channels"] for k, m in yaml.safe_load(text)["modules"].items()}
    assert channels == {
        1: {0: "button", 2: "button"},
        2: {2: "fan"},
        3: {0: {"name": "reading", "type": "temperature"}},
        4: {},
        5: {},
        6: {},
    }
    assert (await _upload(hass, entry, text))["reason"] == "no_changes"
    # A single module does not touch the others
    flow = await _upload(hass, entry, _modules(m2="2: outlet"))
    await _confirm(hass, flow)
    assert entry.options["types"] == {
        "1:0": "door",
        "2:0": "light",
        "2:2": "outlet",
        "3:0": "unused",
    }
    assert entry.options["buttons"] == ["1:2", "1:0"]
    assert len(entry.subentries) == 2


async def test_learning(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """The time gets its usual values when learning is switched on."""
    entry = await set_up()
    text = "{version: 2, learning: {enabled: true, persons: [person.a]}}"
    flow = await _upload(hass, entry, text)
    await _confirm(hass, flow)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options["auto_learn"] is True
    assert entry.options["learn_from"] == "10:00:00"
    assert entry.options["learn_to"] == "15:00:00"


async def test_lamp_error(
    hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp, dali: DaliModule
) -> None:
    """If a lamp does not store it, Home Assistant stays unchanged as well."""
    entry = await set_up(dali=True)
    flow = await _upload(
        hass,
        entry,
        "{version: 2, dali: {groups: [{name: A, module: 6, number: 4, lamps: [5]}]}}",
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
        ("version: 2\nshutters: []\nshutters: []", "file_not_yaml", ""),
        (_modules(m1="0: button, 0: door"), "file_not_yaml", ""),
        ("version: 2\nname: !include /etc/passwd", "file_not_yaml", ""),
        ("hello", "file_other", ""),
        ("version: 1", "file_version", ""),
        ("{version: 2, foo: 1}", "file_invalid", "foo"),
        (
            "{version: 2, dali: {scenes: [{name: A, module: 6, number: 16}]}}",
            "file_invalid",
            "dali → scenes → 1 → number",
        ),
        (
            _modules(m1="0: {name: ''}"),
            "file_invalid",
            "modules → 1 → channels → 0 → name",
        ),
        (
            _modules(m1="0: {color: red}"),
            "file_invalid",
            "modules → 1 → channels → 0 → color",
        ),
        ("{version: 2, modules: {3: {type: 461, size: 2}}}", "file_modules", "3"),
        (_modules(m1="9: button"), "file_channel", "modules"),
        (_modules(m6="5: light"), "file_channel", "modules"),
        (_modules(m2="0: button"), "file_invalid", "2:0"),
        (_modules(m2="0: shutter"), "file_invalid", "2:0"),
        (_modules(m1="0: {type: door, double_tap: false}"), "file_combination", "1:0"),
        (_modules(m2="0: {type: light, inverted: true}"), "file_combination", "2:0"),
        (_modules(m1="0: {name: A, type: unused}"), "file_name", "1:0"),
        (_modules(m1="0: {area: A, type: unused}"), "file_name", "1:0"),
        (
            _modules(m1="0: {area: ''}"),
            "file_invalid",
            "modules → 1 → channels → 0 → area",
        ),
        (_modules(m3="0: temperature"), "file_missing", "3:0"),
        (_modules(m4="0: {name: A, type: dimmer, minimum: 9}"), "file_missing", "4:0"),
        (
            _modules(m2="1: light")[:-1]
            + ", shutters: [{name: B, up: 2:0, down: 2:1}]}",
            "file_relay",
            "2:1",
        ),
        ("{version: 2, learning: {enabled: true}}", "no_person", ""),
        (
            "{version: 2, shutters: [{name: A, up: 2:0, down: 2:0}]}",
            "file_used_twice",
            "shutters: A",
        ),
        (
            "{version: 2, shutters: [{name: A, up: 2:0, down: 2:1, up_time: 9}]}",
            "file_combination",
            "shutters: A",
        ),
        (
            _modules(m4="0: {name: A, type: dimmer, minimum: 9, maximum: 9, curve: 1}"),
            "file_combination",
            "4:0",
        ),
        (
            _modules(m3="0: {name: A, type: water, signal: step, factor: 1}"),
            "file_invalid",
            "3:0",
        ),
        (
            _modules(m3="0: {name: A, type: other, signal: step}"),
            "file_combination",
            "3:0",
        ),
        (
            "{version: 2, dali: {groups: [{name: A, module: 5, number: 1}]}}",
            "file_channel",
            "groups: A",
        ),
        (
            "{version: 2, dali: {groups: [{name: A, module: 6, number: 1, lamps: [9]}]}}",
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
    assert data["modules"] == {}  # the stored modules are wrong in this test
    assert (await client.get(f"/api/{DOMAIN}/config/other")).status == 404

    stranger = await hass_client_no_auth()
    assert (await stranger.get(path)).status == 401
    header = {"Authorization": f"Bearer {hass_read_only_access_token}"}
    assert (await stranger.get(path, headers=header)).status == 401
    assert "authSig=" in url

    flow = await _upload(hass, entry, CONFIG)
    assert flow["reason"] == "not_loaded"
