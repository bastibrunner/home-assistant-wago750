"""Buttons."""

from typing import Any, override

from wg750xxx.core import ButtonEvent, ButtonInput, Module

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import ChannelEntity, WagoEntity, channels_of
from .hub import WagoConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    async_add_entities(
        ButtonEntity(entry, module, channel)
        for module, channel in channels_of(entry.runtime_data, ButtonInput)
    )


class ButtonEntity(ChannelEntity[ButtonInput], EventEntity):
    """Button with its gestures."""

    _attr_translation_key = "button"

    def __init__(
        self, entry: WagoConfigEntry, module: Module, channel: ButtonInput
    ) -> None:
        """Create the entity with the gestures that the button can report."""
        super().__init__(entry, module, channel)
        self._attr_event_types = [
            event.value
            for event in ButtonEvent
            if event is not ButtonEvent.DOUBLE_TAP or channel.config.double_tap
        ]

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the gestures. The connection must not repeat the last one."""
        await WagoEntity.async_added_to_hass(self)
        self.async_on_remove(self._channel.subscribe(self._pressed))

    @callback
    def _pressed(self, _: Any, event: ButtonEvent, __: Any) -> None:
        """Report a gesture."""
        self._trigger_event(event.value)
        self.async_write_ha_state()
