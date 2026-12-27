"""Digital inputs and failures of DALI lamps."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from wg750xxx.core import DigitalInput, Lamp

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .channel_types import SWITCH, platform_of, type_of
from .entity import ChannelEntity, WagoEntity, channels_of, dali_modules, device_link
from .hub import WagoConfigEntry


@dataclass(frozen=True, kw_only=True)
class FailureDescription(BinarySensorEntityDescription):
    """Description of a failure."""

    is_on: Callable[[Lamp], bool]


FAILURES = [
    FailureDescription(
        key=key,
        translation_key=key,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on=is_on,
    )
    for key, is_on in (
        ("lamp_failure", lambda lamp: lamp.lamp_failure),
        ("ballast_failure", lambda lamp: lamp.ballast_failure),
    )
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    hub = entry.runtime_data
    async_add_entities(
        DigitalInputEntity(entry, channel, type_of(entry, module, channel))
        for module, channel in channels_of(hub, DigitalInput)
        if platform_of(entry, module, channel) is Platform.BINARY_SENSOR
    )
    async_add_entities(
        FailureEntity(entry, lamp, description)
        for _, dali in dali_modules(hub)
        for lamp in dali.lamps.values()
        for description in FAILURES
    )


class DigitalInputEntity(ChannelEntity[DigitalInput], BinarySensorEntity):
    """Digital input."""

    def __init__(
        self, entry: WagoConfigEntry, channel: DigitalInput, channel_type: str
    ) -> None:
        """Create the entity."""
        super().__init__(entry, channel)
        if channel_type != SWITCH:
            self._attr_device_class = BinarySensorDeviceClass(channel_type)

    @property
    @override
    def is_on(self) -> bool:
        """Last known state."""
        return self._channel.value


class FailureEntity(WagoEntity, BinarySensorEntity):
    """Failure reported by a ballast. Stays available if the lamp does not answer."""

    entity_description: FailureDescription

    def __init__(
        self,
        entry: WagoConfigEntry,
        lamp: Lamp,
        description: FailureDescription,
    ) -> None:
        """Create the entity."""
        super().__init__(entry, f"{lamp.id}_{description.key}")
        self.entity_description = description
        self._lamp = lamp
        self._attr_device_info = device_link(entry, lamp)

    @property
    @override
    def is_on(self) -> bool:
        """Whether there is a failure."""
        return self.entity_description.is_on(self._lamp)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the lamp."""
        await super().async_added_to_hass()
        self.async_on_remove(self._lamp.subscribe_status(self._changed))
