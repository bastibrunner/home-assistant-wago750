"""WAGO 750 fieldbus couplers in Home Assistant."""

import asyncio
import contextlib
from typing import Any

from wg750xxx.core import (
    AnalogInput,
    Channel,
    Counter,
    DaliError,
    DaliModule,
    DigitalInput,
    ModbusError,
    Module,
)

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType

from .actions import async_register_actions
from .channel_types import CHANNEL_PLATFORMS, kind_of, platform_of
from .const import (
    CONF_CHANNEL,
    CONF_DALI,
    CONF_MODULES,
    DOMAIN,
    SUBENTRY_GROUP,
    SUBENTRY_SHUTTER,
)
from .entity import dali_modules, device_identifiers
from .hub import WagoConfigEntry, create_hub, describe_modules, input_key
from .learning import async_setup_learning
from .readings import async_check_scales
from .shutters import (
    CONF_UP,
    TIMES,
    async_close_shutters,
    async_create_shutters,
    async_forget_shutters,
    shutters_of,
)
from .stored import CONF_MODULE, async_clear, check_subentries
from .transfer import ConfigView

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.COVER,
    Platform.EVENT,
    Platform.FAN,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SCENE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VALVE,
]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions and the download of the configuration."""
    async_register_actions(hass)
    hass.http.register_view(ConfigView)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: WagoConfigEntry) -> bool:
    """Connect to the coupler and create all entities."""
    hub = create_hub(entry)
    try:
        await hub.start()
        if describe_modules(hub) != entry.data[CONF_MODULES]:
            raise ValueError("other modules than at the time of the setup")
        # Even queries are commands on the DALI bus, so this needs the consent of the user
        if entry.options.get(CONF_DALI, False):
            for dali in hub.dali:
                await dali.start()
        entry.runtime_data = hub
        _register_devices(hass, entry)
        if entry.options.get(CONF_DALI, False):
            for module, dali in dali_modules(hub):
                await _read_version(hass, entry, module, dali)
        _remove_replaced_entities(hass, entry)
        async_check_scales(hass, entry)
        await async_create_shutters(hass, entry)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        if entry.options.get(CONF_DALI, False):
            for dali in hub.dali:
                check_subentries(hass, entry, SUBENTRY_GROUP, dali)
    except (ModbusError, DaliError) as e:
        await async_close_shutters(hass, entry)
        await hub.stop()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready",
            translation_placeholders={"error": str(e)},
        ) from e
    except ValueError as e:
        # The ids contain the position of the modules and would belong to other channels
        await async_close_shutters(hass, entry)
        await hub.stop()
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="modules_changed",
            translation_placeholders={"error": str(e)},
        ) from e
    except BaseException:
        await async_close_shutters(hass, entry)
        await hub.stop()
        raise

    async def stop(_: Event) -> None:
        await async_close_shutters(hass, entry)
        await hub.stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))
    _follow_changes(entry)
    async_setup_learning(hass, entry)
    return True


def _settings(entry: WagoConfigEntry) -> dict[str, Any]:
    """Return everything that needs a reload to take effect.

    The times of shutters do not, so that learning does not stop the other shutters.
    """
    return {
        "title": entry.title,
        "data": dict(entry.data),
        "options": dict(entry.options),
        "subentries": {
            key: (
                subentry.title,
                {
                    name: value
                    for name, value in subentry.data.items()
                    if name not in TIMES
                }
                if subentry.subentry_type == SUBENTRY_SHUTTER
                else dict(subentry.data),
            )
            for key, subentry in entry.subentries.items()
        },
    }


def _follow_changes(entry: WagoConfigEntry) -> None:
    """Reload after changes and remove deleted groups and scenes from the lamps."""
    known = dict(entry.subentries)
    dali_started = entry.options.get(CONF_DALI, False)
    lock = asyncio.Lock()
    settings = _settings(entry)

    async def update(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
        nonlocal settings
        # An import makes many changes at once; each of them calls this function
        await asyncio.sleep(0)
        async with lock:
            while deleted := known.keys() - entry.subentries.keys():
                subentry = known.pop(deleted.pop())
                for issue in ("not_stored", "learning_failed", "no_scale"):
                    ir.async_delete_issue(
                        hass, DOMAIN, f"{issue}_{subentry.subentry_id}"
                    )
                # With DALI switched off nothing may be sent to the lamps
                if dali_started:
                    await async_clear(entry.runtime_data, subentry)
            if _settings(entry) == settings:
                for key, shutter in shutters_of(hass, entry).items():
                    shutter.set_subentry(entry.subentries[key])
                return
            settings = _settings(entry)
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(update))


async def async_unload_entry(hass: HomeAssistant, entry: WagoConfigEntry) -> bool:
    """Remove the entities and close the connection."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await async_close_shutters(hass, entry)
        await entry.runtime_data.stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Delete the stored positions of the shutters."""
    await async_forget_shutters(hass, entry)


def _register_devices(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Create the coupler, its modules and their lamps, in this order to connect them.

    Lamps and channels are devices, so that each can be assigned to a room with its
    diagnostics and settings.
    """
    registry = dr.async_get(hass)
    hub = entry.runtime_data
    coupler = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        manufacturer="WAGO",
        model=f"750-{hub.modules[0].type.name}",
        name=entry.title,
    )
    devices = {}
    for module in hub.modules[1:]:
        name = module.type.name
        devices[module.id] = registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers=device_identifiers(entry, module),
            manufacturer="WAGO",
            # Digital modules only report their number of channels
            model=f"750-{name}" if name.isdigit() else None,
            translation_key="module",
            translation_placeholders={"number": str(module.index), "type": name},
            via_device_id=coupler.id,
        )
    for module in hub.modules:
        for channel in module.channels:
            if kind_of(channel) and platform_of(entry, module, channel):
                _register_channel(registry, entry, devices[module.id], module, channel)
    for module, dali in dali_modules(hub):
        for lamp in dali.lamps.values():
            registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers=device_identifiers(entry, lamp),
                translation_key="lamp",
                translation_placeholders={"number": str(lamp.number)},
                via_device_id=devices[module.id].id,
            )
    by_index = {module.index: devices[module.id] for module in hub.modules[1:]}
    rooms = {}
    for module in hub.modules:
        for channel in module.channels:
            # Reading, dimmer or shutter instead of the channel, or nothing is connected
            if kind_of(channel) and not platform_of(entry, module, channel):
                old = _find_device(registry, entry, channel)
                if old is not None:
                    rooms[input_key(module, channel)] = old.area_id
                    registry.async_remove_device(old.id)
    for subentry in entry.subentries.values():
        module_device = by_index.get(subentry.data[CONF_MODULE])
        is_new = _find_device(registry, entry, subentry) is None
        device = registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=subentry.subentry_id,
            identifiers=device_identifiers(entry, subentry),
            name=subentry.title,
            via_device_id=module_device.id if module_device else None,
        )
        key = subentry.data.get(CONF_CHANNEL, subentry.data.get(CONF_UP))
        if is_new and device.area_id is None and (area_id := rooms.get(key)):
            registry.async_update_device(device.id, area_id=area_id)


def _find_device(
    registry: dr.DeviceRegistry,
    entry: WagoConfigEntry,
    item: Channel | ConfigSubentry,
) -> dr.DeviceEntry | None:
    """Return the device of a channel or subentry, None if there is none yet."""
    return registry.async_get_device_by_identifier(
        next(iter(device_identifiers(entry, item))), entry.entry_id
    )


def _register_channel(
    registry: dr.DeviceRegistry,
    entry: WagoConfigEntry,
    module_device: dr.DeviceEntry,
    module: Module,
    channel: Channel,
) -> None:
    """Create the device of a channel."""
    is_new = _find_device(registry, entry, channel) is None
    is_input = isinstance(channel, (DigitalInput, AnalogInput))
    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=device_identifiers(entry, channel),
        translation_key=(
            "counter"
            if isinstance(channel, Counter)
            else ("input" if is_input else "output")
        ),
        translation_placeholders={
            "number": str(module.index),
            "type": module.type.name,
            "channel": str(channel.config.index),
        },
        via_device_id=module_device.id,
    )
    if is_new and device.area_id is None and module_device.area_id:
        # Before, the channels belonged to the module and were in its room
        registry.async_update_device(device.id, area_id=module_device.area_id)


async def _read_version(
    hass: HomeAssistant, entry: WagoConfigEntry, module: Module, dali: DaliModule
) -> None:
    """Show the version of a DALI module; without an answer it is left out."""
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        next(iter(device_identifiers(entry, module))), entry.entry_id
    )
    with contextlib.suppress(DaliError):
        version = await dali.setup.query_version()
        if device is not None:
            registry.async_update_device(
                device.id,
                sw_version=str(version.software),
                hw_version=str(version.hardware),
            )


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: WagoConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow to delete devices that are gone, such as lamps with another number now."""
    hub = entry.runtime_data
    used = {(DOMAIN, entry.entry_id)}
    for module in hub.modules:
        used |= device_identifiers(entry, module)
        for channel in module.channels:
            if kind_of(channel) and platform_of(entry, module, channel):
                used |= device_identifiers(entry, channel)
    for subentry in entry.subentries.values():
        used |= device_identifiers(entry, subentry)
    for _, dali in dali_modules(hub):
        for lamp in dali.lamps.values():
            if lamp.available:
                used |= device_identifiers(entry, lamp)
    return not used & device.identifiers


def _remove_replaced_entities(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Remove entities whose channel is shown in another way now.

    This also keeps the single relays of a shutter from being switched on both.
    """
    registry = er.async_get(hass)
    for module in entry.runtime_data.modules:
        for channel in module.channels:
            if kind_of(channel) is None:
                continue
            used = platform_of(entry, module, channel)
            old = [(platform, "") for platform in CHANNEL_PLATFORMS if platform != used]
            if used is not Platform.EVENT:
                old.append((Platform.SWITCH, "_double_tap"))
            for platform, key in old:
                unique_id = f"{entry.entry_id}_{channel.id}{key}"
                if entity_id := registry.async_get_entity_id(
                    platform, DOMAIN, unique_id
                ):
                    registry.async_remove(entity_id)
