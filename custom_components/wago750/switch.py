"""Digital outputs, except for the relays of shutters."""

from typing import Any, override

from wg750xxx.core import DigitalOutput

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import ChannelEntity, channels_of, command_errors
from .hub import WagoConfigEntry
from .shutters import find_shutter


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    async_add_entities(
        DigitalOutputEntity(entry, module, channel)
        for module, channel in channels_of(entry.runtime_data, DigitalOutput)
        if find_shutter(entry, module, channel) is None
    )


class DigitalOutputEntity(ChannelEntity[DigitalOutput], SwitchEntity):
    """Digital output."""

    _attr_translation_key = "output"

    @property
    @override
    def is_on(self) -> bool:
        """Last known state."""
        return self._channel.value

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on."""
        with command_errors():
            await self._channel.write(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off."""
        with command_errors():
            await self._channel.write(False)
