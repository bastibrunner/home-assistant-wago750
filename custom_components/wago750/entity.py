"""Common parts of all entities."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, override

from wg750xxx.core import (
    AnalogInput,
    Channel,
    Counter,
    DaliError,
    DaliModule,
    DigitalInput,
    Hub,
    Lamp,
    ModbusError,
    Module,
)

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .hub import WagoConfigEntry


def channels_of[T: Channel](
    hub: Hub, channel_type: type[T]
) -> Generator[tuple[Module, T]]:
    """Return all channels of a type with their modules."""
    for module in hub.modules:
        for channel in module.channels:
            if isinstance(channel, channel_type):
                yield module, channel


def dali_modules(hub: Hub) -> Generator[tuple[Module, DaliModule]]:
    """Return the DALI masters; without the consent of the user they have no lamps."""
    modules = (module for module in hub.modules if module.type.is_dali)
    yield from zip(modules, hub.dali, strict=True)


def device_identifiers(
    entry: WagoConfigEntry, device: Module | Channel | Lamp | ConfigSubentry
) -> set[tuple[str, str]]:
    """Return how the device of a module, a channel, a lamp or a subentry is found."""
    key = device.subentry_id if isinstance(device, ConfigSubentry) else device.id
    return {(DOMAIN, f"{entry.entry_id}_{key}")}


def device_link(
    entry: WagoConfigEntry, device: Module | Channel | Lamp | ConfigSubentry
) -> DeviceInfo:
    """Assign an entity to a device, which is registered during the setup."""
    return DeviceInfo(identifiers=device_identifiers(entry, device))


def find_device(
    registry: dr.DeviceRegistry,
    entry: WagoConfigEntry,
    item: Module | Channel | ConfigSubentry,
) -> dr.DeviceEntry | None:
    """Return the device of a module, channel or subentry, None if there is none yet."""
    return registry.async_get_device_by_identifier(
        next(iter(device_identifiers(entry, item))), entry.entry_id
    )


def register_channel(
    registry: dr.DeviceRegistry,
    entry: WagoConfigEntry,
    module_device: dr.DeviceEntry,
    module: Module,
    channel: Channel,
) -> None:
    """Create the device of a channel."""
    is_new = find_device(registry, entry, channel) is None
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


@contextmanager
def command_errors() -> Generator[None]:
    """Show errors of the library to the user."""
    try:
        yield
    except (ModbusError, DaliError, TimeoutError) as e:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"error": str(e)},
        ) from e


class WagoEntity(Entity):
    """Entity that depends on the connection to the coupler."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: WagoConfigEntry, unique_id: str) -> None:
        """Create the entity; the id has to be unique within the hub."""
        self._hub = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_{unique_id}"

    @property
    @override
    def available(self) -> bool:
        """Whether the coupler answers."""
        return self._hub.available

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the connection."""
        self.async_on_remove(self._hub.subscribe_available(self._changed))

    @callback
    def _changed(self, *_: Any) -> None:
        """Show the new state."""
        self.async_write_ha_state()


class ChannelEntity[T: Channel](WagoEntity):
    """Entity for a channel of a module, named like the device of the channel."""

    _attr_name = None

    def __init__(self, entry: WagoConfigEntry, channel: T) -> None:
        """Create the entity."""
        super().__init__(entry, channel.id)
        self._channel = channel
        self._attr_device_info = device_link(entry, channel)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the channel."""
        await super().async_added_to_hass()
        self.async_on_remove(self._channel.subscribe(self._changed))
