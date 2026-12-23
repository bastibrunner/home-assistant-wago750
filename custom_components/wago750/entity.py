"""Common parts of all entities."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, override

from wg750xxx.core import Channel, DaliError, DaliModule, Hub, Lamp, ModbusError, Module

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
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
    entry: WagoConfigEntry, device: Module | Lamp | ConfigSubentry
) -> set[tuple[str, str]]:
    """Return how the device of a module, a lamp or a created group or scene is found."""
    key = device.subentry_id if isinstance(device, ConfigSubentry) else device.id
    return {(DOMAIN, f"{entry.entry_id}_{key}")}


def device_link(
    entry: WagoConfigEntry, device: Module | Lamp | ConfigSubentry
) -> DeviceInfo:
    """Assign an entity to a device, which is registered during the setup."""
    return DeviceInfo(identifiers=device_identifiers(entry, device))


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
    """Entity for a channel of a module."""

    def __init__(self, entry: WagoConfigEntry, module: Module, channel: T) -> None:
        """Create the entity."""
        super().__init__(entry, channel.id)
        self._channel = channel
        self._attr_device_info = device_link(entry, module)
        self._attr_translation_placeholders = {"number": str(channel.config.index)}

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the channel."""
        await super().async_added_to_hass()
        self.async_on_remove(self._channel.subscribe(self._changed))
