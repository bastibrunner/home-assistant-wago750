"""The configuration of a coupler as a YAML file.

Everything about a channel is at its module. Only shutters, which need two channels, and
groups and scenes, which are stored in the lamps, have their own sections.

Channels, groups and scenes are recognized by their position. An import therefore changes
what is there already, and its entities keep their ids.
"""

import asyncio
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
import re
from types import MappingProxyType
from typing import Any

from aiohttp import web
import probatio
from wg750xxx.core import (
    AnalogInput,
    AnalogOutput,
    Channel,
    Counter,
    DaliError,
    DaliModule,
    DigitalOutput,
)
from wg750xxx.core.dali import Group, Scene
import yaml

from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    TimeSelector,
)
from homeassistant.util import dt as dt_util, slugify

from .channel_types import BUTTON, DIMMER, PLAIN_TYPES, TYPES, UNUSED, kind_of
from .const import (
    CONF_AUTO_LEARN,
    CONF_BUTTONS,
    CONF_CHANNEL,
    CONF_DALI,
    CONF_FROM,
    CONF_IMMEDIATE,
    CONF_INVERTED,
    CONF_MODULES,
    CONF_PERSONS,
    CONF_TO,
    CONF_TYPES,
    DOMAIN,
    SUBENTRY_DIMMER,
    SUBENTRY_GROUP,
    SUBENTRY_READING,
    SUBENTRY_SCENE,
    SUBENTRY_SHUTTER,
)
from .dimmers import CONF_CURVE, CONF_MAXIMUM, CONF_MINIMUM, number_field
from .entity import (
    channels_of,
    dali_modules,
    device_identifiers,
    find_device,
    register_channel,
)
from .hub import WagoConfigEntry, input_key
from .readings import (
    CONF_FACTOR,
    CONF_HIGH,
    CONF_LOW,
    CONF_QUANTITY,
    CONF_SIGNAL,
    FULL_SCALE,
    QUANTITIES,
    RAW_RANGES,
    SIGNAL_STEP,
    any_number_field,
)
from .shutters import (
    CONF_CONTACT,
    CONF_CURRENT,
    CONF_DOWN,
    CONF_DOWN_TIME,
    CONF_UP,
    CONF_UP_TIME,
    seconds_field,
)
from .stored import CONF_LAMPS, CONF_MODULE, CONF_NUMBER, SCENES_TIMEOUT, find_item

VERSION = 2
MAX_SIZE = 1024 * 1024
URL = f"/api/{DOMAIN}/config/{{entry_id}}"

CONF_AREA = "area"
CONF_CHANNELS = "channels"
CONF_CONNECTION = "connection"
CONF_DOUBLE_TAP = "double_tap"
CONF_ENABLED = "enabled"
CONF_GROUPS = "groups"
CONF_LEARNING = "learning"
CONF_LEVELS = "levels"
CONF_SCENES = "scenes"
CONF_SHUTTERS = "shutters"
CONF_SIZE = "size"
CONF_TYPE = "type"
CONF_VERSION = "version"

# Options that belong to a channel
CHANNEL_OPTIONS = (CONF_BUTTONS, CONF_IMMEDIATE, CONF_INVERTED, CONF_TYPES)
# Name in the file, option and its value without any choice
LEARNING: dict[str, tuple[str, Any]] = {
    CONF_ENABLED: (CONF_AUTO_LEARN, False),
    CONF_PERSONS: (CONF_PERSONS, []),
    "from": (CONF_FROM, "10:00:00"),
    "to": (CONF_TO, "15:00:00"),
}
READING_FIELDS = (CONF_SIGNAL, CONF_FACTOR, CONF_LOW, CONF_HIGH)
DIMMER_FIELDS = (CONF_MINIMUM, CONF_MAXIMUM, CONF_CURVE)
ON_CHANNEL = (SUBENTRY_READING, SUBENTRY_DIMMER)
STORED_IN_LAMPS = (SUBENTRY_GROUP, SUBENTRY_SCENE)


WHOLE_NUMBER = re.compile(r"^[-+]?(?:0|[1-9][0-9]*)$")


class TransferError(Exception):
    """The file can not be used. The key belongs to a translated text."""

    def __init__(self, key: str, where: str = "", detail: str = "") -> None:
        """Remember what is wrong."""
        super().__init__(f"{key}: {where} {detail}")
        self.key = key
        self.placeholders = {"where": where, "detail": detail}


class _Dumper(yaml.SafeDumper):
    """Writes repeated values again instead of a reference."""

    def ignore_aliases(self, data: Any) -> bool:
        """Never use references."""
        return True


class _Line(dict[str, Any]):
    """Something that is written in a single line."""


_Dumper.add_representer(
    _Line,
    lambda dumper, data: dumper.represent_mapping(
        "tag:yaml.org,2002:map", data.items(), flow_style=True
    ),
)


class _Loader(yaml.SafeLoader):
    """Reads 1:2 and 10:00:00 as text and refuses keys that occur twice."""

    yaml_implicit_resolvers = {
        first: [
            (tag, WHOLE_NUMBER if tag.endswith(":int") else pattern)
            for tag, pattern in resolvers
        ]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Any, Any]:
        """Refuse a second section with the same name, which would replace the first."""
        keys = [key.value for key, _ in node.value]
        for key, _ in node.value:
            if keys.count(key.value) > 1:
                raise yaml.constructor.ConstructorError(
                    None, None, f"{key.value!r} occurs twice", key.start_mark
                )
        return super().construct_mapping(node, deep=deep)


def _name(value: Any) -> str:
    """Check a name."""
    if not isinstance(value, str) or not value.strip():
        raise probatio.Invalid("a name is missing")
    return value.strip()


def _area(value: Any) -> str | None:
    """Check the name of an area, None is for no area."""
    return None if value is None else _name(value)


def _whole(minimum: int, maximum: int) -> probatio.All:
    """Check a whole number."""
    return probatio.All(int, probatio.Range(min=minimum, max=maximum))


_KEY = probatio.All(str, probatio.Match(r"^\d+:\d+$"))
_LAMP = _whole(0, 63)


def _expand(value: Any) -> Any:
    """Allow a type instead of all fields."""
    return {CONF_TYPE: value} if isinstance(value, str) else value


_CHANNEL = probatio.All(
    _expand,
    {
        probatio.Optional(CONF_NAME): _name,
        probatio.Optional(CONF_AREA): _area,
        probatio.Optional(CONF_TYPE): str,
        # Which of these fit is only known together with the type
        probatio.Optional(CONF_INVERTED): BooleanSelector(),
        probatio.Optional(CONF_DOUBLE_TAP): BooleanSelector(),
        probatio.Optional(CONF_SIGNAL): probatio.In([SIGNAL_STEP, *RAW_RANGES]),
        probatio.Optional(CONF_FACTOR): any_number_field(),
        probatio.Optional(CONF_LOW): any_number_field(),
        probatio.Optional(CONF_HIGH): any_number_field(),
        probatio.Optional(CONF_MINIMUM): number_field(0, FULL_SCALE, 1),
        probatio.Optional(CONF_MAXIMUM): number_field(1, FULL_SCALE, 1),
        probatio.Optional(CONF_CURVE): number_field(1, 1000, 0.1),
    },
)
_ITEM = {
    probatio.Required(CONF_NAME): _name,
    probatio.Optional(CONF_AREA): _area,
    probatio.Required(CONF_MODULE): _whole(1, 255),
    probatio.Required(CONF_NUMBER): _whole(0, 15),
}

SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_VERSION): int,
        probatio.Optional(CONF_NAME): _name,
        # Only for information, the address is changed in another dialog
        probatio.Optional(CONF_CONNECTION): object,
        probatio.Optional(CONF_MODULES): {
            _whole(1, 255): {
                probatio.Required(CONF_TYPE): probatio.Coerce(str),
                probatio.Required(CONF_SIZE): int,
                probatio.Optional(CONF_CHANNELS): {_whole(0, 255): _CHANNEL},
            }
        },
        probatio.Optional(CONF_SHUTTERS): [
            {
                probatio.Required(CONF_NAME): _name,
                probatio.Optional(CONF_AREA): _area,
                probatio.Required(CONF_UP): _KEY,
                probatio.Required(CONF_DOWN): _KEY,
                probatio.Optional(CONF_UP_TIME): seconds_field(),
                probatio.Optional(CONF_DOWN_TIME): seconds_field(),
                probatio.Optional(CONF_CONTACT): EntitySelector(
                    EntitySelectorConfig(domain="binary_sensor")
                ),
                probatio.Optional(CONF_CURRENT): EntitySelector(
                    EntitySelectorConfig(domain="sensor")
                ),
            }
        ],
        probatio.Optional(CONF_LEARNING): {
            probatio.Optional(CONF_ENABLED): BooleanSelector(),
            probatio.Optional(CONF_PERSONS): EntitySelector(
                EntitySelectorConfig(domain="person", multiple=True)
            ),
            probatio.Optional("from"): TimeSelector(),
            probatio.Optional("to"): TimeSelector(),
        },
        probatio.Optional(CONF_DALI): {
            probatio.Optional(CONF_ENABLED): BooleanSelector(),
            probatio.Optional(CONF_GROUPS): [
                {**_ITEM, probatio.Optional(CONF_LAMPS): [_LAMP]}
            ],
            probatio.Optional(CONF_SCENES): [
                {**_ITEM, probatio.Optional(CONF_LEVELS): {_LAMP: _whole(0, 254)}}
            ],
        },
    }
)


def _controls_dali(entry: WagoConfigEntry) -> bool:
    """Whether the content of the lamps is known."""
    return entry.state is ConfigEntryState.LOADED and entry.options.get(
        CONF_DALI, False
    )


async def _wait_for_scenes(entry: WagoConfigEntry) -> None:
    """Wait until the scenes have been read after a start."""
    async with asyncio.timeout(SCENES_TIMEOUT):
        for _, dali in dali_modules(entry.runtime_data):
            await dali.wait_for_scenes()


def missing_lamps(entry: WagoConfigEntry) -> list[int]:
    """Return the lamps that do not answer, so that their groups may be unknown."""
    if not _controls_dali(entry):
        return []
    return [
        number
        for _, dali in dali_modules(entry.runtime_data)
        for number in _missing(dali)
    ]


def _missing(dali: DaliModule) -> list[int]:
    """Return the lamps of a module that do not answer."""
    return [number for number, lamp in dali.lamps.items() if not lamp.available]


def _content(item: Group | Scene) -> list[int] | dict[int, int]:
    """Return what the lamps store."""
    return (
        sorted(item.members)
        if isinstance(item, Group)
        else dict(sorted(item.levels.items()))
    )


def _plain(value: Any) -> Any:
    """Write 4000 instead of 4000.0."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _devices_of(
    hass: HomeAssistant, entry: WagoConfigEntry
) -> dict[str, dr.DeviceEntry]:
    """Return the devices of the channels.

    The ids start with the position of the module, its type and the number of the channel.
    So they are also known without a connection. The ids of lamps look alike but end with
    "dali". Readings, dimmers and shutters have their own devices instead.
    """
    pattern = re.compile(rf"{re.escape(entry.entry_id)}_(\d+)_[^_]+_(\d+)_(?!dali$).+")
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return {
        f"{found[1]}:{found[2]}": device
        for device in devices
        for domain, identifier in device.identifiers
        if domain == DOMAIN and (found := pattern.fullmatch(identifier))
    }


def _names_of(hass: HomeAssistant, entry: WagoConfigEntry) -> dict[str, str]:
    """Return the names the user gave to the channels."""
    return {
        key: device.name_by_user
        for key, device in _devices_of(hass, entry).items()
        if device.name_by_user
    }


def _area_of(hass: HomeAssistant, device: dr.DeviceEntry | None) -> dict[str, str]:
    """Return the area of a device as it is written to the file."""
    if device is None or device.area_id is None:
        return {}
    area = ar.async_get(hass).async_get_area(device.area_id)
    return {CONF_AREA: area.name} if area else {}


def _find_area(hass: HomeAssistant, name: str) -> ar.AreaEntry | None:
    """Return the area with a name or alias."""
    registry = ar.async_get(hass)
    if area := registry.async_get_area_by_name(name):
        return area
    return next(iter(registry.async_get_areas_by_alias(name)), None)


def _number_of(key: str) -> int:
    """Return the number of a channel within its module."""
    return int(key.split(":")[1])


def _order(key: str) -> tuple[int, int]:
    """Sort channels by their position."""
    return _module_of(key), _number_of(key)


# Kind and position of an entry, or None and the channel, with the name of the area
type _Areas = list[tuple[str | None, Any, str | None]]
type _Subentry = tuple[str, str, Mapping[str, Any]]


def _relays(subentries: Iterable[_Subentry]) -> set[str]:
    """Return the channels of all shutters."""
    return {
        data[key]
        for kind, _, data in subentries
        if kind == SUBENTRY_SHUTTER
        for key in (CONF_UP, CONF_DOWN)
    }


def _describe(
    options: Mapping[str, Any], names: dict[str, str], subentries: list[_Subentry]
) -> dict[str, dict[str, Any]]:
    """Return everything about the channels as it is written to the file.

    Channels without any setting are left out, and so are those of shutters.
    """
    types = options.get(CONF_TYPES, {})
    buttons, immediate, inverted = (
        options.get(name, []) for name in (CONF_BUTTONS, CONF_IMMEDIATE, CONF_INVERTED)
    )
    own = {
        data[CONF_CHANNEL]: (title, data)
        for kind, title, data in subentries
        if kind in ON_CHANNEL
    }
    relays = _relays(subentries)
    result: dict[str, dict[str, Any]] = {}
    for key in sorted({*types, *buttons, *inverted, *names, *own} - relays, key=_order):
        values: dict[str, Any] = {}
        if key in own:
            title, data = own[key]
            values |= {
                CONF_NAME: title,
                CONF_TYPE: data.get(CONF_QUANTITY, DIMMER),
                **{
                    name: _plain(data[name])
                    for name in (*READING_FIELDS, *DIMMER_FIELDS)
                    if name in data
                },
            }
        else:
            if key in names:
                values[CONF_NAME] = names[key]
            if key in buttons:
                values[CONF_TYPE] = BUTTON
            elif key in types:
                values[CONF_TYPE] = types[key]
            if key in inverted:
                values[CONF_INVERTED] = True
            if key in immediate:
                values[CONF_DOUBLE_TAP] = False
        result[key] = values
    return result


def _subentries_of(entry: WagoConfigEntry) -> list[_Subentry]:
    """Return the kinds, names and settings of the present entries."""
    return [(s.subentry_type, s.title, s.data) for s in entry.subentries.values()]


async def async_export(hass: HomeAssistant, entry: WagoConfigEntry) -> str:
    """Return the configuration. The content of groups and scenes needs DALI.

    Raises a TimeoutError while the scenes are still being read.
    """
    if with_content := _controls_dali(entry):
        await _wait_for_scenes(entry)
    channels = _describe(entry.options, _names_of(hass, entry), _subentries_of(entry))
    registry = dr.async_get(hass)
    areas = {
        key: _area_of(hass, device) for key, device in _devices_of(hass, entry).items()
    }
    for subentry in entry.subentries.values():
        if subentry.subentry_type in ON_CHANNEL:
            areas[subentry.data[CONF_CHANNEL]] = _area_of(
                hass, find_device(registry, entry, subentry)
            )
    for key in sorted(areas, key=_order):
        if areas[key]:
            values = channels.pop(key, {})
            name = {CONF_NAME: values.pop(CONF_NAME)} if CONF_NAME in values else {}
            channels[key] = {**name, **areas[key], **values}
    stored: dict[str, list[_Line]] = {
        SUBENTRY_SHUTTER: [],
        SUBENTRY_GROUP: [],
        SUBENTRY_SCENE: [],
    }
    for subentry in entry.subentries.values():
        kind = subentry.subentry_type
        if kind not in stored:
            continue
        data = {key: _plain(value) for key, value in subentry.data.items()}
        if kind == SUBENTRY_SHUTTER:
            del data[CONF_MODULE]  # part of the channel
        elif with_content and (item := find_item(entry.runtime_data, subentry)):
            dali = next(
                dali
                for module, dali in dali_modules(entry.runtime_data)
                if module.index == data[CONF_MODULE]
            )
            # Something incomplete would remove lamps when it is imported
            if not _missing(dali):
                key = CONF_LAMPS if kind == SUBENTRY_GROUP else CONF_LEVELS
                data[key] = _content(item)
        area = _area_of(hass, find_device(registry, entry, subentry))
        stored[kind].append(_Line({CONF_NAME: subentry.title, **area, **data}))
    result: dict[str, Any] = {
        CONF_VERSION: VERSION,
        CONF_NAME: entry.title,
        CONF_CONNECTION: {key: entry.data[key] for key in (CONF_HOST, CONF_PORT)},
        CONF_MODULES: {
            index: {
                **module,
                CONF_CHANNELS: {
                    _number_of(key): (
                        values[CONF_TYPE]
                        if values.keys() == {CONF_TYPE}
                        else _Line(values)
                    )
                    for key, values in sorted(
                        channels.items(), key=lambda item: _order(item[0])
                    )
                    if _module_of(key) == index
                },
            }
            for index, module in enumerate(entry.data[CONF_MODULES])
            if index
        },
        CONF_SHUTTERS: stored[SUBENTRY_SHUTTER],
        CONF_LEARNING: {
            key: entry.options.get(option, default)
            for key, (option, default) in LEARNING.items()
        },
        CONF_DALI: {
            CONF_ENABLED: entry.options.get(CONF_DALI, False),
            CONF_GROUPS: stored[SUBENTRY_GROUP],
            CONF_SCENES: stored[SUBENTRY_SCENE],
        },
    }
    return yaml.dump(
        result, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=1000
    )


@dataclass
class Plan:
    """What an import changes."""

    title: str
    options: dict[str, Any]
    changed_options: list[str]
    add: list[ConfigSubentry] = field(default_factory=list)
    change: list[tuple[ConfigSubentry, str, dict[str, Any]]] = field(
        default_factory=list
    )
    remove: list[ConfigSubentry] = field(default_factory=list)
    # Name, group or scene, and what the lamps are to store
    write: list[tuple[str, Group | Scene, Any]] = field(default_factory=list)
    # Old and new names of channels, None is the name given by the integration
    names: dict[str, tuple[str | None, str | None]] = field(default_factory=dict)
    # What changes at the channels, for the user
    channels: list[str] = field(default_factory=list)
    # New areas of channels and of subentries by their id, None is for no area
    areas: dict[str, str | None] = field(default_factory=dict)
    subentry_areas: dict[str, str | None] = field(default_factory=dict)
    # The same for the user: names of devices by their new area
    moved: dict[str | None, list[str]] = field(default_factory=dict)
    new_areas: list[str] = field(default_factory=list)


def _readable(data: Any, path: list[Any]) -> list[str]:
    """Return a place in the file. People count the entries of a list from 1."""
    result = []
    for part in path:
        is_list = isinstance(data, list)
        result.append(str(part + 1) if is_list else str(part))
        try:
            data = data[part]
        except KeyError, IndexError, TypeError:
            data = None
    return result


def parse(content: bytes) -> dict[str, Any]:
    """Read a file and check everything that does not depend on the coupler."""
    if len(content) > MAX_SIZE:
        raise TransferError("file_not_yaml", detail="> 1 MB")
    try:
        # A safe loader: it only creates simple values and does not include other files
        data = yaml.load(content.decode("utf-8-sig"), Loader=_Loader)  # noqa: S506
    except (yaml.YAMLError, ValueError, RecursionError) as e:
        raise TransferError("file_not_yaml", detail=str(e)) from e
    if not isinstance(data, dict) or CONF_VERSION not in data:
        raise TransferError("file_other")
    if data[CONF_VERSION] != VERSION:
        raise TransferError("file_version", detail=str(data[CONF_VERSION]))
    try:
        result: dict[str, Any] = SCHEMA(data)
    except probatio.Invalid as e:
        error = e.errors[0] if isinstance(e, probatio.MultipleInvalid) else e
        path = _readable(data, error.path)
        raise TransferError("file_invalid", " → ".join(path), error.msg) from e
    return result


async def async_plan(
    hass: HomeAssistant, entry: WagoConfigEntry, data: dict[str, Any]
) -> Plan:
    """Compare a file with the present configuration. Nothing is changed.

    Sections, and modules without a list of channels, stay as they are. If a module has
    such a list, its other channels are reset. Areas only change if they are given,
    because they are usually assigned in the user interface.
    """
    areas: _Areas = []
    modules = data.get(CONF_MODULES, {})
    _check_modules(entry, modules)
    dali = data.get(CONF_DALI, {})
    plan = Plan(
        title=data.get(CONF_NAME, entry.title),
        options=dict(entry.options),
        changed_options=[],
    )
    if dali.get(CONF_ENABLED, plan.options.get(CONF_DALI, False)) != plan.options.get(
        CONF_DALI, False
    ):
        plan.options[CONF_DALI] = dali[CONF_ENABLED]
    _plan_learning(plan, data.get(CONF_LEARNING, {}))

    # The lamps are only known, and may only be changed, if DALI is and stays switched on
    write = _controls_dali(entry) and plan.options.get(CONF_DALI, False)
    if write and (dali.get(CONF_GROUPS) or dali.get(CONF_SCENES)):
        await _wait_for_scenes(entry)
    for section, kind, given in (
        (CONF_SHUTTERS, SUBENTRY_SHUTTER, data.get(CONF_SHUTTERS)),
        (CONF_GROUPS, SUBENTRY_GROUP, dali.get(CONF_GROUPS)),
        (CONF_SCENES, SUBENTRY_SCENE, dali.get(CONF_SCENES)),
    ):
        if given is None:
            continue
        wanted = []
        used: set[str] = set()
        for item in given:
            values = dict(item)
            title = values.pop(CONF_NAME)
            has_area, area = CONF_AREA in values, values.pop(CONF_AREA, None)
            where = f"{section}: {title}"
            content = None
            if kind in STORED_IN_LAMPS:
                key = CONF_LAMPS if kind == SUBENTRY_GROUP else CONF_LEVELS
                content = values.pop(key, None)
            for position in CHECKS[kind](entry, where, values):
                if position in used:
                    raise TransferError("file_used_twice", where, position)
                used.add(position)
            wanted.append((title, values))
            if has_area:
                areas.append((kind, _position(kind, values), area))
            if write and content is not None:
                _plan_content(entry, plan, kind, where, title, values, content)
        _compare(entry, plan, kind, wanted)
    _plan_channels(
        hass,
        entry,
        plan,
        {
            index: module[CONF_CHANNELS]
            for index, module in modules.items()
            if CONF_CHANNELS in module
        },
        areas,
    )
    _plan_areas(hass, entry, plan, areas)
    plan.changed_options = [
        key for key, value in plan.options.items() if entry.options.get(key) != value
    ]
    return plan


def _plan_areas(
    hass: HomeAssistant, entry: WagoConfigEntry, plan: Plan, areas: _Areas
) -> None:
    """Find out which devices get another area, and which areas are new."""
    registry = dr.async_get(hass)
    devices = _devices_of(hass, entry)
    names = _names_of(hass, entry) | {key: new for key, (_, new) in plan.names.items()}
    changed = {s.subentry_id: (title, data) for s, title, data in plan.change}
    subentries = {}
    for subentry in (*entry.subentries.values(), *plan.add):
        if subentry not in plan.remove:
            title, data = changed.get(
                subentry.subentry_id, (subentry.title, subentry.data)
            )
            kind = subentry.subentry_type
            subentries[kind, _position(kind, data)] = subentry, title
    for kind, position, name in areas:
        if kind is None:
            device, title = devices.get(position), names.get(position) or position
        else:
            subentry, title = subentries[kind, position]
            device = find_device(registry, entry, subentry)
        old = device.area_id if device else None
        area = _find_area(hass, name) if name is not None else None
        if old == (area.id if area else None) and (name is None or area):
            continue
        if area:
            name = area.name
        elif name is not None:
            # The same name in another spelling is the same area
            same = (n for n in plan.new_areas if n.casefold() == name.casefold())
            if (known := next(same, None)) is None:
                plan.new_areas.append(name)
            name = known or name
        if kind is None:
            plan.areas[position] = name
        else:
            plan.subentry_areas[subentry.subentry_id] = name
        plan.moved.setdefault(name, []).append(title)


def _plan_learning(plan: Plan, given: dict[str, Any]) -> None:
    """Take over the settings for learning."""
    for key, value in given.items():
        option, default = LEARNING[key]
        if plan.options.get(option, default) != value:
            plan.options[option] = value
    if given and plan.options.get(CONF_AUTO_LEARN):
        for option, default in LEARNING.values():
            plan.options.setdefault(option, default)
    if problem := check_options(plan.options):
        raise TransferError(problem[1])


def _planned(entry: WagoConfigEntry, plan: Plan) -> list[_Subentry]:
    """Return the entries as they are after the import."""
    changed = {s.subentry_id: (title, data) for s, title, data in plan.change}
    removed = {s.subentry_id for s in plan.remove}
    return [
        (s.subentry_type, *changed.get(key, (s.title, s.data)))
        for key, s in entry.subentries.items()
        if key not in removed
    ] + [(s.subentry_type, s.title, s.data) for s in plan.add]


def _plan_channels(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    plan: Plan,
    modules: dict[int, dict[int, dict[str, Any]]],
    areas: _Areas,
) -> None:
    """Find out what changes at the channels of the given modules."""
    old_names = _names_of(hass, entry)
    before = _describe(entry.options, old_names, _subentries_of(entry))
    kinds = {
        input_key(module, channel): kind
        for module, channel in channels_of(entry.runtime_data, Channel)
        if (kind := kind_of(channel))
    }
    relays = _relays(_planned(entry, plan))

    def is_kept(key: str) -> bool:
        return _module_of(key) not in modules

    wanted: dict[str, list[tuple[str, dict[str, Any]]]] = {
        kind: [
            (s.title, dict(s.data))
            for s in entry.subentries.values()
            if s.subentry_type == kind and is_kept(s.data[CONF_CHANNEL])
        ]
        for kind in ON_CHANNEL
    }
    chosen: dict[str, set[str]] = {
        name: {key for key in entry.options.get(name, []) if is_kept(key)}
        for name in (CONF_BUTTONS, CONF_IMMEDIATE, CONF_INVERTED)
    }
    old_types = entry.options.get(CONF_TYPES, {})
    # The type of a relay is hidden while a shutter uses it
    types = {k: v for k, v in old_types.items() if is_kept(k) or k in relays}
    names = {key: name for key, name in old_names.items() if is_kept(key)}

    for index, channels in modules.items():
        for number, given in channels.items():
            key = f"{index}:{number}"
            if key not in kinds:
                raise TransferError("file_channel", CONF_MODULES, key)
            if key in relays:
                raise TransferError("file_relay", key)
            kind = kinds[key]
            values = dict(given)
            name = values.pop(CONF_NAME, None)
            channel_type = values.pop(CONF_TYPE, PLAIN_TYPES[kind][0])
            has_area, area = CONF_AREA in values, values.pop(CONF_AREA, None)
            _check_fields(key, kind, channel_type, name or area, values)
            if has_area and channel_type in (BUTTON, *PLAIN_TYPES[kind]):
                areas.append((None, key, area))
            if values.get(CONF_INVERTED):
                chosen[CONF_INVERTED].add(key)
            if channel_type == BUTTON:
                chosen[CONF_BUTTONS].add(key)
                if not values.get(CONF_DOUBLE_TAP, True):
                    chosen[CONF_IMMEDIATE].add(key)
            elif channel_type not in PLAIN_TYPES[kind]:
                if name is None:
                    raise TransferError("file_missing", key, CONF_NAME)
                subentry_type = SUBENTRY_READING
                data = {CONF_CHANNEL: key, **values}
                if channel_type == DIMMER:
                    subentry_type = SUBENTRY_DIMMER
                else:
                    data[CONF_QUANTITY] = channel_type
                CHECKS[subentry_type](entry, key, data)
                wanted[subentry_type].append((name, data))
                if has_area:
                    areas.append((subentry_type, key, area))
                name = None  # it belongs to the reading or dimmer
            elif channel_type != PLAIN_TYPES[kind][0]:
                types[key] = channel_type
            if name is not None:
                names[key] = name
            # Without effect at present, so it is no change
            if (
                key in old_types
                and key not in types
                and before.get(key, {}).get(CONF_TYPE) == channel_type
            ):
                types[key] = old_types[key]

    if modules:
        for subentry_type, items in wanted.items():
            _compare(entry, plan, subentry_type, items)
    for option, keys in chosen.items():
        if keys != set(entry.options.get(option, [])):
            plan.options[option] = sorted(keys, key=_order)
    if types != old_types:
        plan.options[CONF_TYPES] = dict(
            sorted(types.items(), key=lambda i: _order(i[0]))
        )

    subentries = _planned(entry, plan)
    # Their devices are replaced or removed
    own = {data[CONF_CHANNEL] for kind, _, data in subentries if kind in ON_CHANNEL}
    without_device = (
        relays
        | own
        | {
            key
            for key, channel_type in types.items()
            if channel_type == UNUSED and key not in chosen[CONF_BUTTONS]
        }
    )
    for key in sorted({*old_names, *names} - without_device, key=_order):
        if old_names.get(key) != names.get(key):
            plan.names[key] = (old_names.get(key), names.get(key))
    after = _describe(plan.options, names, subentries)
    # The others are shown as entries
    shown = (before.keys() | after.keys()) - relays - own
    plan.channels = [
        _difference(key, before.get(key, {}), after.get(key, {}))
        for key in sorted(shown, key=_order)
        if before.get(key) != after.get(key)
    ]


def _check_fields(
    where: str, kind: str, channel_type: str, label: str | None, values: dict[str, Any]
) -> None:
    """Check that the type fits to the channel and everything else to the type.

    The label is the name or area, which need a device.
    """
    if channel_type not in (allowed := TYPES[kind]):
        raise TransferError(
            "file_invalid", where, f"{channel_type} ({', '.join(allowed)})"
        )
    fields: tuple[str, ...] = ()
    if kind == "digital_input":
        is_button = channel_type == BUTTON
        fields = (CONF_INVERTED, CONF_DOUBLE_TAP) if is_button else (CONF_INVERTED,)
    elif channel_type == DIMMER:
        fields = DIMMER_FIELDS
    elif channel_type not in PLAIN_TYPES[kind]:
        fields = READING_FIELDS
    if wrong := [key for key in values if key not in fields]:
        raise TransferError(
            "file_combination",
            where,
            ", ".join([f"{CONF_TYPE}: {channel_type}", *wrong]),
        )
    needed = DIMMER_FIELDS if channel_type == DIMMER else ()
    missing = [key for key in needed if key not in values]
    if missing:
        raise TransferError("file_missing", where, ", ".join(missing))
    if label is not None and channel_type == UNUSED:
        raise TransferError("file_name", where)


def _difference(key: str, before: dict[str, Any], after: dict[str, Any]) -> str:
    """Describe the change of a channel."""
    old, new = before.get(CONF_NAME), after.get(CONF_NAME)
    text = f"{key} {new or old or ''}".rstrip()
    if old and old != new:
        text = f"{key} {old} → {new or '–'}"
    old_values, values = (
        {k: v for k, v in item.items() if k != CONF_NAME} for item in (before, after)
    )
    if old_values != values:
        shown = yaml.safe_dump(
            values, default_flow_style=True, sort_keys=False, width=1000
        )
        text += f" ({shown.strip().strip('{}') or '–'})"
    return text


def _check_modules(entry: WagoConfigEntry, modules: dict[int, dict[str, Any]]) -> None:
    """Refuse a file for other modules, whose channels would be different ones."""
    present = entry.data[CONF_MODULES]
    for index, module in modules.items():
        found = present[index] if index < len(present) else None
        if {key: module[key] for key in (CONF_TYPE, CONF_SIZE)} != found:
            text = [
                f"{m[CONF_TYPE]} ({m[CONF_SIZE]})" if m else "–"
                for m in (module, found)
            ]
            raise TransferError("file_modules", str(index), " / ".join(text))


def _find(entry: WagoConfigEntry, where: str, key: str, *types: type[Channel]) -> Any:
    """Return the channel."""
    for channel_type in types:
        for module, channel in channels_of(entry.runtime_data, channel_type):
            if input_key(module, channel) == key:
                return channel
    raise TransferError("file_channel", where, key)


def check_options(options: dict[str, Any]) -> tuple[str, str] | None:
    """Return the field and the error of options that do not fit together."""
    if not set(options.get(CONF_IMMEDIATE, [])) <= set(options.get(CONF_BUTTONS, [])):
        return CONF_IMMEDIATE, "no_button"
    if options.get(CONF_AUTO_LEARN) and not options.get(CONF_PERSONS):
        return CONF_PERSONS, "no_person"
    if options.get(CONF_FROM, "10:00:00") >= options.get(CONF_TO, "15:00:00"):
        return CONF_TO, "too_early"
    return None


def _module_of(key: str) -> int:
    """Return the position of the module of a channel."""
    return int(key.split(":")[0])


def _check_reading(
    entry: WagoConfigEntry, where: str, data: dict[str, Any]
) -> list[str]:
    """Check a reading and return the used channels."""
    channel = _find(entry, where, data[CONF_CHANNEL], AnalogInput, Counter)
    is_counter = isinstance(channel, Counter)
    counted = QUANTITIES[data[CONF_QUANTITY]].counted
    signal = data.get(CONF_SIGNAL)
    is_step = signal == SIGNAL_STEP
    problem = None
    if counted is not None and counted != is_counter:
        problem = f"{CONF_QUANTITY}, {CONF_CHANNEL}"
    elif signal is None:
        pass  # the reading has no value until it is chosen
    elif is_counter and not is_step:
        problem = f"{CONF_SIGNAL}, {CONF_CHANNEL}"
    elif is_step and not data.get(CONF_FACTOR):
        problem = f"{CONF_SIGNAL}, {CONF_FACTOR}"
    elif not is_step and (
        CONF_LOW not in data
        or CONF_HIGH not in data
        or data[CONF_LOW] == data[CONF_HIGH]
    ):
        problem = f"{CONF_SIGNAL}, {CONF_LOW}, {CONF_HIGH}"
    if problem:
        raise TransferError("file_combination", where, problem)
    data[CONF_MODULE] = _module_of(data[CONF_CHANNEL])
    return [data[CONF_CHANNEL]]


def _check_dimmer(
    entry: WagoConfigEntry, where: str, data: dict[str, Any]
) -> list[str]:
    """Check a dimmer and return the used channels."""
    _find(entry, where, data[CONF_CHANNEL], AnalogOutput)
    if data[CONF_MINIMUM] >= data[CONF_MAXIMUM]:
        raise TransferError(
            "file_combination", where, f"{CONF_MINIMUM}, {CONF_MAXIMUM}"
        )
    data[CONF_MODULE] = _module_of(data[CONF_CHANNEL])
    return [data[CONF_CHANNEL]]


def _check_shutter(
    entry: WagoConfigEntry, where: str, data: dict[str, Any]
) -> list[str]:
    """Check a shutter and return the used channels."""
    relays = [data[CONF_UP], data[CONF_DOWN]]
    for key in relays:
        _find(entry, where, key, DigitalOutput)
    if (CONF_UP_TIME in data) != (CONF_DOWN_TIME in data):
        raise TransferError(
            "file_combination", where, f"{CONF_UP_TIME}, {CONF_DOWN_TIME}"
        )
    data[CONF_MODULE] = _module_of(data[CONF_UP])
    return relays


def _check_stored(
    entry: WagoConfigEntry, where: str, data: dict[str, Any]
) -> list[str]:
    """Check a group or a scene and return its number."""
    modules = [module.index for module, _ in dali_modules(entry.runtime_data)]
    if data[CONF_MODULE] not in modules:
        raise TransferError("file_channel", where, str(data[CONF_MODULE]))
    return [f"{data[CONF_MODULE]}:{data[CONF_NUMBER]}"]


CHECKS: dict[str, Callable[[WagoConfigEntry, str, dict[str, Any]], list[str]]] = {
    SUBENTRY_READING: _check_reading,
    SUBENTRY_DIMMER: _check_dimmer,
    SUBENTRY_SHUTTER: _check_shutter,
    SUBENTRY_GROUP: _check_stored,
    SUBENTRY_SCENE: _check_stored,
}


def _plan_content(
    entry: WagoConfigEntry,
    plan: Plan,
    kind: str,
    where: str,
    title: str,
    data: dict[str, Any],
    content: list[int] | dict[int, int],
) -> None:
    """Remember to write a group or scene if the lamps store something else."""
    dali = next(
        dali
        for module, dali in dali_modules(entry.runtime_data)
        if module.index == data[CONF_MODULE]
    )
    for number in content:
        if number not in dali.lamps:
            raise TransferError("file_lamp", where, str(number))
    item = (dali.groups if kind == SUBENTRY_GROUP else dali.scenes)[data[CONF_NUMBER]]
    if isinstance(content, list):
        content = sorted(set(content))
    if _content(item) != content:
        plan.write.append((title, item, content))


def _position(kind: str, data: Any) -> Any:
    """Return what identifies an entry within its kind."""
    if kind in STORED_IN_LAMPS:
        return data[CONF_MODULE], data[CONF_NUMBER]
    if kind == SUBENTRY_SHUTTER:
        return frozenset((data[CONF_UP], data[CONF_DOWN]))
    return data[CONF_CHANNEL]


def _compare(
    entry: WagoConfigEntry,
    plan: Plan,
    kind: str,
    wanted: list[tuple[str, dict[str, Any]]],
) -> None:
    """Find out what is new, changed and gone.

    Entries are found by their position, and after moving to another channel by their name.
    """
    old = [s for s in entry.subentries.values() if s.subentry_type == kind]
    found: dict[int, ConfigSubentry] = {}

    def match(same: Callable[[ConfigSubentry, str, dict[str, Any]], bool]) -> None:
        for index, (title, data) in enumerate(wanted):
            if index in found:
                continue
            for subentry in old:
                if same(subentry, title, data):
                    found[index] = subentry
                    old.remove(subentry)
                    break

    match(lambda s, _, data: _position(kind, s.data) == _position(kind, data))
    if kind not in STORED_IN_LAMPS:
        match(lambda s, title, _: s.title == title)
    for index, (title, data) in enumerate(wanted):
        if (subentry := found.get(index)) is None:
            plan.add.append(
                ConfigSubentry(
                    data=MappingProxyType(data),
                    subentry_type=kind,
                    title=title,
                    unique_id=None,
                )
            )
        elif subentry.title != title or dict(subentry.data) != data:
            plan.change.append((subentry, title, data))
    plan.remove += old


async def async_write_lamps(plan: Plan) -> None:
    """Store the groups and scenes in the lamps."""
    for title, item, content in plan.write:
        try:
            if isinstance(item, Group):
                await item.set_members(content)
            else:
                await item.store(content)
        except DaliError as e:
            raise DaliError(f"{title}: {e}") from e


@callback
def async_apply(hass: HomeAssistant, entry: WagoConfigEntry, plan: Plan) -> None:
    """Change the entry without any interruption, so that it reloads only once."""
    _apply_channels(hass, entry, plan)
    entries = hass.config_entries
    for subentry in plan.remove:
        entries.async_remove_subentry(entry, subentry.subentry_id)
    for subentry, title, data in plan.change:
        entries.async_update_subentry(entry, subentry, title=title, data=data)
    for subentry in plan.add:
        entries.async_add_subentry(entry, subentry)
    registry = dr.async_get(hass)
    for key, name in plan.subentry_areas.items():
        device = registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=key,
            identifiers=device_identifiers(entry, entry.subentries[key]),
            name=entry.subentries[key].title,
        )
        registry.async_update_device(device.id, area_id=_area_id(hass, name))
    entries.async_update_entry(entry, title=plan.title, options=plan.options)


@callback
def _area_id(hass: HomeAssistant, name: str | None) -> str | None:
    """Return the id of an area, which is created if there is none."""
    if name is None:
        return None
    area = _find_area(hass, name) or ar.async_get(hass).async_create(name)
    return area.id


@callback
def _apply_channels(hass: HomeAssistant, entry: WagoConfigEntry, plan: Plan) -> None:
    """Change names and areas before the reload, so that new entities get matching ids."""
    registry = dr.async_get(hass)
    for module, channel in channels_of(entry.runtime_data, Channel):
        key = input_key(module, channel)
        if kind_of(channel) is None or not (key in plan.names or key in plan.areas):
            continue
        if find_device(registry, entry, channel) is None:
            # It was not used or, for example, a reading until now
            module_device = find_device(registry, entry, module)
            assert module_device is not None
            register_channel(registry, entry, module_device, module, channel)
        device = find_device(registry, entry, channel)
        assert device is not None
        if key in plan.names:
            registry.async_update_device(device.id, name_by_user=plan.names[key][1])
        if key in plan.areas:
            registry.async_update_device(
                device.id, area_id=_area_id(hass, plan.areas[key])
            )


class ConfigView(HomeAssistantView):
    """Download of the file. The dialog creates a signed link to it."""

    url = URL
    name = f"api:{DOMAIN}:config"

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        """Return the file."""
        if not request[KEY_HASS_USER].is_admin:
            raise Unauthorized
        hass = request.app[KEY_HASS]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            return self.json_message("Not found", HTTPStatus.NOT_FOUND)
        try:
            text = await async_export(hass, entry)
        except TimeoutError, RuntimeError:
            return self.json_message(
                "The scenes are still being read", HTTPStatus.SERVICE_UNAVAILABLE
            )
        name = f"{slugify(entry.title)}_{dt_util.now():%Y-%m-%d}.yaml"
        return web.Response(
            body=text.encode(),
            content_type="application/yaml",
            charset="utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "Cache-Control": "no-store",
            },
        )
