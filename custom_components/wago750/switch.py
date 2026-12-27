"""Digital outputs, and settings of digital inputs."""

from dataclasses import dataclass
from typing import Any, override

from wg750xxx.core import DigitalInput, DigitalOutput, Module

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .channel_types import BUTTON, UNUSED, platform_of, type_of
from .const import CONF_IMMEDIATE, CONF_INVERTED
from .entity import WagoEntity, channels_of, device_link
from .hub import WagoConfigEntry, input_key
from .outputs import OutputEntity


@dataclass(frozen=True, kw_only=True)
class SettingDescription(SwitchEntityDescription):
    """Description of a setting, which is stored as a list of inputs in the options."""

    option: str
    # The inputs in the list are those that are switched off
    opposite: bool = False
    only_buttons: bool = False


SETTINGS = [
    SettingDescription(
        key="inverted", translation_key="inverted", option=CONF_INVERTED
    ),
    SettingDescription(
        key="double_tap",
        translation_key="double_tap",
        option=CONF_IMMEDIATE,
        opposite=True,
        only_buttons=True,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    async_add_entities(
        OutputSwitch(entry, channel, type_of(entry, module, channel))
        for module, channel in channels_of(entry.runtime_data, DigitalOutput)
        if platform_of(entry, module, channel) is Platform.SWITCH
    )
    for module, channel in channels_of(entry.runtime_data, DigitalInput):
        channel_type = type_of(entry, module, channel)
        async_add_entities(
            SettingEntity(entry, module, channel, description)
            for description in SETTINGS
            if channel_type != UNUSED
            and (channel_type == BUTTON or not description.only_buttons)
        )


class OutputSwitch(OutputEntity, SwitchEntity):
    """Switch or outlet."""

    def __init__(
        self, entry: WagoConfigEntry, channel: DigitalOutput, channel_type: str
    ) -> None:
        """Create the entity."""
        super().__init__(entry, channel)
        self._attr_device_class = SwitchDeviceClass(channel_type)


class SettingEntity(WagoEntity, SwitchEntity):
    """Setting of a digital input; the same as in the options of the coupler."""

    _attr_entity_category = EntityCategory.CONFIG
    entity_description: SettingDescription

    def __init__(
        self,
        entry: WagoConfigEntry,
        module: Module,
        channel: DigitalInput,
        description: SettingDescription,
    ) -> None:
        """Create the entity."""
        super().__init__(entry, f"{channel.id}_{description.key}")
        self.entity_description = description
        self._entry = entry
        self._key = input_key(module, channel)
        self._attr_device_info = device_link(entry, channel)

    @property
    @override
    def is_on(self) -> bool:
        """Whether it is switched on in the options."""
        listed = self._key in self._entry.options.get(
            self.entity_description.option, []
        )
        return listed != self.entity_description.opposite

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on."""
        self._set(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off."""
        self._set(False)

    def _set(self, value: bool) -> None:
        """Change the options; the entry reloads itself if they are different."""
        if value == self.is_on:
            return
        option = self.entity_description.option
        options = dict(self._entry.options)
        others = [key for key in options.get(option, []) if key != self._key]
        listed = value != self.entity_description.opposite
        options[option] = [*others, self._key] if listed else others
        self.hass.config_entries.async_update_entry(self._entry, options=options)
        self.async_write_ha_state()
