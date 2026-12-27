"""What is connected to a channel. This decides which device and entity it gets."""

from types import MappingProxyType
from typing import Any

from wg750xxx.core import (
    AnalogInput,
    AnalogOutput,
    Channel,
    Counter,
    DigitalInput,
    DigitalOutput,
    Module,
)

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .const import (
    CONF_BUTTONS,
    CONF_CHANNEL,
    CONF_IMMEDIATE,
    CONF_TYPES,
    DOMAIN,
    SUBENTRY_DIMMER,
    SUBENTRY_READING,
)
from .dimmers import DEFAULTS
from .entity import device_identifiers
from .hub import WagoConfigEntry, input_key
from .readings import (
    CONF_FACTOR,
    CONF_MODULE,
    CONF_QUANTITY,
    CONF_SIGNAL,
    QUANTITIES,
    SIGNAL_STEP,
    SUGGESTED_FACTORS,
    find_reading,
)
from .shutters import find_shutter

BUTTON = "button"
DIMMER = "dimmer"
NUMBER = "number"
RAW = "raw"
SHUTTER = "shutter"
SWITCH = "switch"
UNUSED = "unused"

# Kinds of channels, whose names are also used for the translations
KINDS: dict[str, type[Channel]] = {
    "digital_input": DigitalInput,
    "digital_output": DigitalOutput,
    "analog_input": AnalogInput,
    "analog_output": AnalogOutput,
    "counter": Counter,
}
# Types that are stored in the options, the first one is used without any choice. All of
# a digital input except for the first and the last are also device classes.
PLAIN_TYPES = {
    "digital_input": [
        SWITCH,
        "motion",
        "occupancy",
        "door",
        "window",
        "garage_door",
        "smoke",
        "gas",
        "moisture",
        "vibration",
        "tamper",
        "problem",
        "running",
        "light",
        UNUSED,
    ],
    "digital_output": [SWITCH, "outlet", "light", "fan", "valve", UNUSED],
    "analog_input": [RAW, UNUSED],
    "analog_output": [NUMBER, UNUSED],
    "counter": [RAW, UNUSED],
}
# Types with settings of their own, stored in another way
_OTHER_TYPES = {
    "digital_input": [BUTTON],
    "digital_output": [],
    "analog_input": [key for key, item in QUANTITIES.items() if not item.counted],
    "analog_output": [DIMMER],
    "counter": [key for key, item in QUANTITIES.items() if item.counted is not False],
}
TYPES = {
    kind: [types[0], *_OTHER_TYPES[kind], *types[1:]]
    for kind, types in PLAIN_TYPES.items()
}
# Platforms with an entity that has the id of the channel
CHANNEL_PLATFORMS = (
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.FAN,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VALVE,
)


def kind_of(channel: Channel) -> str | None:
    """Return the kind of a channel, None for DALI lamps."""
    return next((k for k, cls in KINDS.items() if isinstance(channel, cls)), None)


def subentry_of(
    entry: WagoConfigEntry, module: Module, channel: Channel
) -> ConfigSubentry | None:
    """Return the reading, dimmer or shutter that uses the channel."""
    if isinstance(channel, AnalogOutput):
        return find_reading(entry, module, channel, SUBENTRY_DIMMER)
    if isinstance(channel, DigitalOutput):
        return find_shutter(entry, module, channel)
    return find_reading(entry, module, channel)


def type_of(entry: WagoConfigEntry, module: Module, channel: Channel) -> str:
    """Return the type of a channel."""
    kind = kind_of(channel)
    assert kind is not None
    key = input_key(module, channel)
    if subentry := subentry_of(entry, module, channel):
        if kind == "digital_output":
            return SHUTTER
        if kind == "analog_output":
            return DIMMER
        return str(subentry.data[CONF_QUANTITY])
    if kind == "digital_input" and key in entry.options.get(CONF_BUTTONS, []):
        return BUTTON
    stored = entry.options.get(CONF_TYPES, {}).get(key)
    return stored if stored in PLAIN_TYPES[kind] else PLAIN_TYPES[kind][0]


def platform_of(
    entry: WagoConfigEntry, module: Module, channel: Channel
) -> Platform | None:
    """Return the platform of the entity with the id of the channel, None without one."""
    channel_type = type_of(entry, module, channel)
    if channel_type == UNUSED or subentry_of(entry, module, channel):
        return None
    match channel:
        case DigitalInput():
            is_button = channel_type == BUTTON
            return Platform.EVENT if is_button else Platform.BINARY_SENSOR
        case DigitalOutput():
            if channel_type in (SWITCH, "outlet"):
                return Platform.SWITCH
            return Platform(channel_type)
        case AnalogOutput():
            return Platform.NUMBER
    return Platform.SENSOR


def _new_data(
    entry: WagoConfigEntry, module: Module, channel: Channel, channel_type: str
) -> dict[str, Any]:
    """Return the data of a reading or dimmer that is created by choosing a type.

    How to convert the signal of a sensor is only known in some cases. Otherwise the
    reading has no value until the user tells it.
    """
    data: dict[str, Any] = {
        CONF_CHANNEL: input_key(module, channel),
        CONF_MODULE: module.index,
    }
    if channel_type == DIMMER:
        return data | DEFAULTS
    data[CONF_QUANTITY] = channel_type
    factor = 1.0 if channel_type == "other" else None
    if channel_type == "temperature":
        factor = SUGGESTED_FACTORS.get(module.type.name)
    if factor is not None:
        data |= {CONF_SIGNAL: SIGNAL_STEP, CONF_FACTOR: factor}
    return data


def _is_unnamed(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    module: Module,
    subentry: ConfigSubentry,
) -> bool:
    """Whether the title is not from the user but starts with the name of the module."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        next(iter(device_identifiers(entry, module))), entry.entry_id
    )
    names = (device.name if device else None, f"{module.index} ({module.type.name})")
    return subentry.title.startswith(tuple(name for name in names if name))


@callback
def async_set_type(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    module: Module,
    channel: Channel,
    channel_type: str,
) -> None:
    """Change the type; the entry reloads itself.

    Settings made by the user are never deleted by this.
    """
    old_type = type_of(entry, module, channel)
    if channel_type == old_type:
        return
    kind = kind_of(channel)
    assert kind is not None
    key = input_key(module, channel)
    subentry = subentry_of(entry, module, channel)
    needs_subentry = channel_type in _OTHER_TYPES[kind] and channel_type != BUTTON
    entries = hass.config_entries
    if subentry is not None:
        has_defaults = old_type != SHUTTER and dict(subentry.data) == _new_data(
            entry, module, channel, old_type
        )
        untouched = has_defaults and _is_unnamed(hass, entry, module, subentry)
        if not untouched and not needs_subentry:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="type_in_use",
                translation_placeholders={"name": subentry.title},
            )
        if not needs_subentry:
            entries.async_remove_subentry(entry, subentry.subentry_id)
        else:
            data = {**subentry.data, CONF_QUANTITY: channel_type}
            if has_defaults or CONF_SIGNAL not in data:
                data = _new_data(entry, module, channel, channel_type)
            entries.async_update_subentry(entry, subentry, data=data)
    elif needs_subentry:
        # The new device takes over the name
        device = dr.async_get(hass).async_get_device_by_identifier(
            next(iter(device_identifiers(entry, channel))), entry.entry_id
        )
        name = device and (device.name_by_user or device.name)
        entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(_new_data(entry, module, channel, channel_type)),
                subentry_type=(
                    SUBENTRY_DIMMER if channel_type == DIMMER else SUBENTRY_READING
                ),
                title=name
                or f"{module.index} ({module.type.name}): {channel.config.index}",
                unique_id=None,
            ),
        )

    options = dict(entry.options)
    types = {k: v for k, v in options.get(CONF_TYPES, {}).items() if k != key}
    if channel_type in PLAIN_TYPES[kind][1:]:
        types[key] = channel_type
    options[CONF_TYPES] = types
    if kind == "digital_input":
        buttons = [k for k in options.get(CONF_BUTTONS, []) if k != key]
        if channel_type == BUTTON:
            buttons.append(key)
        else:
            # Only buttons may be listed there
            options[CONF_IMMEDIATE] = [
                k for k in options.get(CONF_IMMEDIATE, []) if k != key
            ]
        options[CONF_BUTTONS] = buttons
    entries.async_update_entry(entry, options=options)
