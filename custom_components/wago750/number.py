"""Analog outputs without a dimmer, and the fade time of DALI lamps."""

from typing import override

from wg750xxx.core import AnalogOutput, Lamp, Module

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SUBENTRY_DIMMER
from .entity import ChannelEntity, WagoEntity, channels_of, command_errors, device_link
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
    async_add_entities(
        FadeTimeEntity(entry, lamp) for _, lamp in channels_of(entry.runtime_data, Lamp)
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


class FadeTimeEntity(WagoEntity, NumberEntity):
    """Time a lamp takes for a new brightness, stored in the lamp.

    The lamp only knows 16 values and uses the closest one.
    """

    _attr_translation_key = "fade_time"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_native_min_value = 0
    _attr_native_max_value = 90.5
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX
    # Only looks at the value known by the library, nothing is sent
    _attr_should_poll = True

    def __init__(self, entry: WagoConfigEntry, lamp: Lamp) -> None:
        """Create the entity."""
        super().__init__(entry, f"{lamp.id}_fade_time")
        self._lamp = lamp
        self._attr_device_info = device_link(entry, lamp)

    @property
    @override
    def available(self) -> bool:
        """Whether the lamp answers."""
        return super().available and self._lamp.available

    @property
    @override
    def native_value(self) -> float:
        """Last known value."""
        return round(self._lamp.fade_time, 1)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Store the closest value in the lamp."""
        with command_errors():
            await self._lamp.setup.set_fade_time(value)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the lamp."""
        await super().async_added_to_hass()
        self.async_on_remove(self._lamp.subscribe_status(self._changed))
