"""Analog outputs without a dimmer, with the numbers expected by the modules."""

from typing import override

from wg750xxx.core import AnalogOutput, Module

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SUBENTRY_DIMMER
from .entity import ChannelEntity, channels_of, command_errors
from .hub import WagoConfigEntry
from .readings import find_reading


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    async_add_entities(
        AnalogOutputEntity(entry, module, channel)
        for module, channel in channels_of(entry.runtime_data, AnalogOutput)
        if find_reading(entry, module, channel, SUBENTRY_DIMMER) is None
    )


class AnalogOutputEntity(ChannelEntity[AnalogOutput], NumberEntity):
    """Analog output."""

    _attr_translation_key = "output"
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    def __init__(
        self, entry: WagoConfigEntry, module: Module, channel: AnalogOutput
    ) -> None:
        """Create the entity with the limits of the module."""
        super().__init__(entry, module, channel)
        self._attr_native_min_value = channel.minimum
        self._attr_native_max_value = channel.maximum

    @property
    @override
    def native_value(self) -> int:
        """Last known value."""
        return self._channel.value

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the output."""
        with command_errors():
            await self._channel.write(round(value))
