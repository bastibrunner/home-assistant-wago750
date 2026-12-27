"""Types of the channels."""

from typing import override

from wg750xxx.core import Channel, Module

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .channel_types import SHUTTER, TYPES, async_set_type, kind_of, type_of
from .entity import WagoEntity, device_link
from .hub import WagoConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    async_add_entities(
        ChannelTypeEntity(entry, module, channel, kind)
        for module in entry.runtime_data.modules
        for channel in module.channels
        if (kind := kind_of(channel))
    )


class ChannelTypeEntity(WagoEntity, SelectEntity):
    """What is connected to a channel. Belongs to the module, as it creates the device."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, entry: WagoConfigEntry, module: Module, channel: Channel, kind: str
    ) -> None:
        """Create the entity."""
        super().__init__(entry, f"{channel.id}_type")
        self._entry = entry
        self._module = module
        self._channel = channel
        self._attr_device_info = device_link(entry, module)
        self._attr_translation_key = f"{kind}_type"
        self._attr_translation_placeholders = {"number": str(channel.config.index)}
        self._attr_options = list(TYPES[kind])
        if type_of(entry, module, channel) == SHUTTER:
            # Needs two relays, so it can not be chosen here
            self._attr_options.append(SHUTTER)

    @property
    @override
    def current_option(self) -> str:
        """Present type."""
        return type_of(self._entry, self._module, self._channel)

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the type."""
        async_set_type(self.hass, self._entry, self._module, self._channel, option)
        self.async_write_ha_state()
