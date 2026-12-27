"""Analog inputs and counters, as readings or with the numbers of the modules."""

from typing import override

from wg750xxx.core import AnalogInput, Channel, Counter

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .channel_types import platform_of
from .entity import ChannelEntity, WagoEntity, channels_of, device_link
from .hub import WagoConfigEntry
from .readings import CONF_QUANTITY, QUANTITIES, convert, find_reading


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    hub = entry.runtime_data
    async_add_entities(
        AnalogInputEntity(entry, channel)
        for module, channel in channels_of(hub, AnalogInput)
        if platform_of(entry, module, channel) is Platform.SENSOR
    )
    async_add_entities(
        CounterEntity(entry, channel)
        for module, channel in channels_of(hub, Counter)
        if platform_of(entry, module, channel) is Platform.SENSOR
    )
    for module in hub.modules:
        for channel in module.channels:
            if subentry := find_reading(entry, module, channel):
                async_add_entities(
                    [ReadingEntity(entry, channel, subentry)],
                    config_subentry_id=subentry.subentry_id,
                )


class AnalogInputEntity(ChannelEntity[AnalogInput], SensorEntity):
    """Analog input."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    @override
    def native_value(self) -> int:
        """Last known value."""
        return self._channel.value


class CounterEntity(ChannelEntity[Counter], SensorEntity):
    """Counter; it may also run backwards."""

    _attr_state_class = SensorStateClass.TOTAL

    @property
    @override
    def native_value(self) -> int:
        """Last known counter reading."""
        return self._channel.value


class ReadingEntity(WagoEntity, SensorEntity):
    """Channel with a name, a unit and a scale given by the user."""

    _attr_name = None

    def __init__(
        self, entry: WagoConfigEntry, channel: Channel, subentry: ConfigSubentry
    ) -> None:
        """Create the entity."""
        super().__init__(entry, subentry.subentry_id)
        self._channel = channel
        self._data = dict(subentry.data)
        self._is_counter = isinstance(channel, Counter)
        quantity = QUANTITIES[self._data[CONF_QUANTITY]]
        self._attr_device_info = device_link(entry, subentry)
        self._attr_device_class = quantity.device_class
        self._attr_native_unit_of_measurement = quantity.unit
        if self._is_counter:
            # Setting the counter to 0 is not a negative consumption
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        else:
            self._attr_state_class = SensorStateClass.MEASUREMENT
            if quantity.device_class is not None:
                self._attr_suggested_display_precision = 1

    @property
    @override
    def native_value(self) -> float | None:
        """Last known value."""
        return convert(self._channel.value, self._data, counter=self._is_counter)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the channel."""
        await super().async_added_to_hass()
        self.async_on_remove(self._channel.subscribe(self._changed))
