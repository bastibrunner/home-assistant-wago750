"""WAGO 750 fieldbus couplers in Home Assistant."""

from wg750xxx.core import ButtonInput, DaliError, DigitalInput, ModbusError

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import CONF_DALI, CONF_MODULES, DOMAIN
from .entity import dali_modules, device_identifiers
from .hub import WagoConfigEntry, create_hub, describe_modules

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SCENE,
    Platform.SENSOR,
    Platform.SWITCH,
]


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
        _remove_replaced_entities(hass, entry)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except (ModbusError, DaliError) as e:
        await hub.stop()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="not_ready",
            translation_placeholders={"error": str(e)},
        ) from e
    except ValueError as e:
        # The ids contain the position of the modules and would belong to other channels
        await hub.stop()
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="modules_changed",
            translation_placeholders={"error": str(e)},
        ) from e
    except BaseException:
        await hub.stop()
        raise

    async def stop(_: Event) -> None:
        await hub.stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WagoConfigEntry) -> bool:
    """Remove the entities and close the connection."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.stop()
    return unloaded


def _register_devices(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Create the coupler, its modules and their lamps, in this order to connect them.

    Lamps are devices, so that each can be assigned to a room with its diagnostics.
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
    for module, dali in dali_modules(hub):
        for lamp in dali.lamps.values():
            registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers=device_identifiers(entry, lamp),
                translation_key="lamp",
                translation_placeholders={"number": str(lamp.number)},
                via_device_id=devices[module.id].id,
            )


def _remove_replaced_entities(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Remove the binary sensor of an input that is a button now, and the other way round."""
    registry = er.async_get(hass)
    for channel in entry.runtime_data.channels:
        if isinstance(channel, DigitalInput):
            old = (
                Platform.BINARY_SENSOR
                if isinstance(channel, ButtonInput)
                else Platform.EVENT
            )
            unique_id = f"{entry.entry_id}_{channel.id}"
            if entity_id := registry.async_get_entity_id(old, DOMAIN, unique_id):
                registry.async_remove(entity_id)
