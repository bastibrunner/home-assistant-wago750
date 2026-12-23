"""Analog inputs and counters, with the numbers reported by the modules."""

from typing import override

from wg750xxx.core import AnalogInput, Counter

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import ChannelEntity, channels_of
from .hub import WagoConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    hub = entry.runtime_data
    async_add_entities(
        AnalogInputEntity(entry, module, channel)
        for module, channel in channels_of(hub, AnalogInput)
    )
    async_add_entities(
        CounterEntity(entry, module, channel)
        for module, channel in channels_of(hub, Counter)
    )


class AnalogInputEntity(ChannelEntity[AnalogInput], SensorEntity):
    """Analog input."""

    _attr_translation_key = "input"
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    @override
    def native_value(self) -> int:
        """Last known value."""
        return self._channel.value


class CounterEntity(ChannelEntity[Counter], SensorEntity):
    """Counter; it may also run backwards."""

    _attr_translation_key = "counter"
    _attr_state_class = SensorStateClass.TOTAL

    @property
    @override
    def native_value(self) -> int:
        """Last known counter reading."""
        return self._channel.value
