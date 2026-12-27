"""The configuration of a coupler as a YAML file.

Inputs, outputs, groups and scenes are recognized by their position. An import therefore
changes what is there already, and its entities keep their ids.
"""

import asyncio
from collections.abc import Callable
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
    DigitalInput,
    DigitalOutput,
)
from wg750xxx.core.dali import Group, Scene
import yaml

from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    TimeSelector,
)
from homeassistant.util import dt as dt_util, slugify

from .channel_types import KINDS, PLAIN_TYPES, UNUSED, kind_of, platform_of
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
from .entity import channels_of, dali_modules, find_device, register_channel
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

VERSION = 1
MAX_SIZE = 1024 * 1024
URL = f"/api/{DOMAIN}/config/{{entry_id}}"

CONF_CONNECTION = "connection"
CONF_LEVELS = "levels"
CONF_NAMES = "names"
CONF_OPTIONS = "options"
CONF_SIZE = "size"
CONF_TYPE = "type"
CONF_VERSION = "version"

# Sections of the file
SECTIONS = {
    "readings": SUBENTRY_READING,
    "dimmers": SUBENTRY_DIMMER,
    "shutters": SUBENTRY_SHUTTER,
    "groups": SUBENTRY_GROUP,
    "scenes": SUBENTRY_SCENE,
}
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


def _whole(minimum: int, maximum: int) -> probatio.All:
    """Check a whole number."""
    return probatio.All(int, probatio.Range(min=minimum, max=maximum))


_KEY = probatio.All(str, probatio.Match(r"^\d+:\d+$"))
_LAMP = _whole(0, 63)
_ITEM = {
    probatio.Required(CONF_NAME): _name,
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
            }
        },
        probatio.Optional(CONF_OPTIONS): {
            probatio.Optional(CONF_BUTTONS): [_KEY],
            probatio.Optional(CONF_IMMEDIATE): [_KEY],
            probatio.Optional(CONF_INVERTED): [_KEY],
            probatio.Optional(CONF_TYPES): {_KEY: str},
            probatio.Optional(CONF_DALI): BooleanSelector(),
            probatio.Optional(CONF_AUTO_LEARN): BooleanSelector(),
            probatio.Optional(CONF_PERSONS): EntitySelector(
                EntitySelectorConfig(domain="person", multiple=True)
            ),
            probatio.Optional(CONF_FROM): TimeSelector(),
            probatio.Optional(CONF_TO): TimeSelector(),
        },
        probatio.Optional(CONF_NAMES): {_KEY: _name},
        probatio.Optional("readings"): [
            {
                probatio.Required(CONF_NAME): _name,
                probatio.Required(CONF_CHANNEL): _KEY,
                probatio.Required(CONF_QUANTITY): probatio.In(list(QUANTITIES)),
                probatio.Optional(CONF_SIGNAL): probatio.In([SIGNAL_STEP, *RAW_RANGES]),
                probatio.Optional(CONF_FACTOR): any_number_field(),
                probatio.Optional(CONF_LOW): any_number_field(),
                probatio.Optional(CONF_HIGH): any_number_field(),
            }
        ],
        probatio.Optional("dimmers"): [
            {
                probatio.Required(CONF_NAME): _name,
                probatio.Required(CONF_CHANNEL): _KEY,
                probatio.Required(CONF_MINIMUM): number_field(0, FULL_SCALE, 1),
                probatio.Required(CONF_MAXIMUM): number_field(1, FULL_SCALE, 1),
                probatio.Required(CONF_CURVE): number_field(1, 1000, 0.1),
            }
        ],
        probatio.Optional("shutters"): [
            {
                probatio.Required(CONF_NAME): _name,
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
        probatio.Optional("groups"): [
            {**_ITEM, probatio.Optional(CONF_LAMPS): [_LAMP]}
        ],
        probatio.Optional("scenes"): [
            {**_ITEM, probatio.Optional(CONF_LEVELS): {_LAMP: _whole(0, 254)}}
        ],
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


def _names_of(hass: HomeAssistant, entry: WagoConfigEntry) -> dict[str, str]:
    """Return the names the user gave to the channels.

    Readings, dimmers and shutters have their own name instead.
    """
    registry = dr.async_get(hass)
    return {
        input_key(module, channel): device.name_by_user
        for module, channel in channels_of(entry.runtime_data, Channel)
        if kind_of(channel)
        and platform_of(entry, module, channel)
        and (device := find_device(registry, entry, channel))
        and device.name_by_user
    }


async def async_export(hass: HomeAssistant, entry: WagoConfigEntry) -> str:
    """Return the configuration.

    The names need a connection, the content of groups and scenes also needs DALI.

    Raises a TimeoutError while the scenes are still being read.
    """
    if with_content := _controls_dali(entry):
        await _wait_for_scenes(entry)
    result: dict[str, Any] = {
        CONF_VERSION: VERSION,
        CONF_NAME: entry.title,
        CONF_CONNECTION: {key: entry.data[key] for key in (CONF_HOST, CONF_PORT)},
        CONF_MODULES: {
            index: dict(module)
            for index, module in enumerate(entry.data[CONF_MODULES])
            if index
        },
        CONF_OPTIONS: dict(entry.options),
    }
    if entry.state is ConfigEntryState.LOADED:
        result[CONF_NAMES] = _names_of(hass, entry)
    for section, kind in SECTIONS.items():
        result[section] = items = []
        for subentry in entry.subentries.values():
            if subentry.subentry_type != kind:
                continue
            data = {key: _plain(value) for key, value in subentry.data.items()}
            if kind not in STORED_IN_LAMPS:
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
            items.append({CONF_NAME: subentry.title, **data})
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
        # People count from 1
        path = [str(p + 1) if isinstance(p, int) else str(p) for p in error.path]
        raise TransferError("file_invalid", " → ".join(path), error.msg) from e
    return result


async def async_plan(
    hass: HomeAssistant, entry: WagoConfigEntry, data: dict[str, Any]
) -> Plan:
    """Compare a file with the present configuration. Nothing is changed.

    Sections and options that are missing in the file stay as they are.
    """
    _check_modules(entry, data.get(CONF_MODULES, {}))
    options = {**entry.options, **data.get(CONF_OPTIONS, {})}
    _check_options(entry, options)
    plan = Plan(
        title=data.get(CONF_NAME, entry.title),
        options=options,
        changed_options=[
            key for key, value in options.items() if entry.options.get(key) != value
        ],
    )
    # The lamps are only known, and may only be changed, if DALI is and stays switched on
    write = _controls_dali(entry) and options.get(CONF_DALI, False)
    if write and any(data.get(section) for section in ("groups", "scenes")):
        await _wait_for_scenes(entry)
    for section, kind in SECTIONS.items():
        if section not in data:
            continue
        wanted = []
        used: set[str] = set()
        for given in data[section]:
            values = dict(given)
            title = values.pop(CONF_NAME)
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
            if write and content is not None:
                _plan_content(entry, plan, kind, where, title, values, content)
        _compare(entry, plan, kind, wanted)
    if CONF_NAMES in data:
        _plan_names(hass, entry, plan, data[CONF_NAMES])
    return plan


def _plan_names(
    hass: HomeAssistant, entry: WagoConfigEntry, plan: Plan, names: dict[str, str]
) -> None:
    """Find out which channels get another name.

    Only channels that have their own device after the import can have one.
    """
    subentries = {key: s.data for key, s in entry.subentries.items()}
    for subentry in plan.remove:
        del subentries[subentry.subentry_id]
    for subentry, _, data in plan.change:
        subentries[subentry.subentry_id] = data
    without_device = {
        data[key]
        for data in (*subentries.values(), *(s.data for s in plan.add))
        for key in (CONF_CHANNEL, CONF_UP, CONF_DOWN)
        if key in data
    }
    without_device |= {
        key
        for key, channel_type in plan.options.get(CONF_TYPES, {}).items()
        if channel_type == UNUSED and key not in plan.options.get(CONF_BUTTONS, [])
    }
    for key in names:
        _find(entry, CONF_NAMES, key, *KINDS.values())
        if key in without_device:
            raise TransferError("file_name", CONF_NAMES, key)
    old = _names_of(hass, entry)
    for key in {**old, **names}:
        if key not in without_device and old.get(key) != names.get(key):
            plan.names[key] = (old.get(key), names.get(key))


def _check_modules(entry: WagoConfigEntry, modules: dict[int, dict[str, Any]]) -> None:
    """Refuse a file for other modules, whose channels would be different ones."""
    present = entry.data[CONF_MODULES]
    for index, module in modules.items():
        found = present[index] if index < len(present) else None
        if module != found:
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


def _check_options(entry: WagoConfigEntry, options: dict[str, Any]) -> None:
    """Check the same as the dialog."""
    for name in (CONF_BUTTONS, CONF_IMMEDIATE, CONF_INVERTED):
        for key in options.get(name, []):
            _find(entry, f"{CONF_OPTIONS}: {name}", key, DigitalInput)
    for key, channel_type in options.get(CONF_TYPES, {}).items():
        where = f"{CONF_OPTIONS}: {CONF_TYPES}: {key}"
        kind = kind_of(_find(entry, where, key, *KINDS.values()))
        if channel_type not in (allowed := PLAIN_TYPES[kind or ""]):
            raise TransferError(
                "file_invalid", where, f"{channel_type} ({', '.join(allowed)})"
            )
    if problem := check_options(options):
        raise TransferError(problem[1])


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
    _apply_names(hass, entry, plan)
    entries = hass.config_entries
    for subentry in plan.remove:
        entries.async_remove_subentry(entry, subentry.subentry_id)
    for subentry, title, data in plan.change:
        entries.async_update_subentry(entry, subentry, title=title, data=data)
    for subentry in plan.add:
        entries.async_add_subentry(entry, subentry)
    entries.async_update_entry(entry, title=plan.title, options=plan.options)


@callback
def _apply_names(hass: HomeAssistant, entry: WagoConfigEntry, plan: Plan) -> None:
    """Rename the channels before the reload, so that new entities get matching ids."""
    registry = dr.async_get(hass)
    for module, channel in channels_of(entry.runtime_data, Channel):
        if kind_of(channel) is None or input_key(module, channel) not in plan.names:
            continue
        if find_device(registry, entry, channel) is None:
            # It was not used or, for example, a reading until now
            module_device = find_device(registry, entry, module)
            assert module_device is not None
            register_channel(registry, entry, module_device, module, channel)
        device = find_device(registry, entry, channel)
        assert device is not None
        _, name = plan.names[input_key(module, channel)]
        registry.async_update_device(device.id, name_by_user=name)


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
