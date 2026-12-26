"""Buttons to set up DALI lamps and shutters."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from wg750xxx.core import DaliModule, Lamp, Module

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .actions import async_assign_new_lamps, async_find_lamps
from .const import CONF_DALI, DOMAIN
from .entity import WagoEntity, command_errors, dali_modules, device_link
from .hub import WagoConfigEntry
from .learning import async_start_learning
from .shutters import Shutter, shutters_of


@dataclass(frozen=True, kw_only=True)
class ModuleButtonDescription(ButtonEntityDescription):
    """Description of a button at the DALI module."""

    press: Callable[[HomeAssistant, WagoConfigEntry, DaliModule], Awaitable[Any]]


MODULE_BUTTONS = [
    ModuleButtonDescription(
        key="find_lamps", translation_key="find_lamps", press=async_find_lamps
    ),
    ModuleButtonDescription(
        key="assign_new_lamps",
        translation_key="assign_new_lamps",
        press=lambda hass, entry, dali: async_assign_new_lamps(
            hass, entry, dali, light_up=True
        ),
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    for key, shutter in shutters_of(hass, entry).items():
        if shutter.current_sensor:
            async_add_entities([LearnEntity(entry, shutter)], config_subentry_id=key)
    if not entry.options.get(CONF_DALI, False):
        return
    for module, dali in dali_modules(entry.runtime_data):
        async_add_entities(BlinkEntity(entry, lamp) for lamp in dali.lamps.values())
        async_add_entities(
            ModuleButtonEntity(entry, module, dali, description)
            for description in MODULE_BUTTONS
        )


class BlinkEntity(WagoEntity, ButtonEntity):
    """Lets a lamp blink to find it."""

    _attr_device_class = ButtonDeviceClass.IDENTIFY
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: WagoConfigEntry, lamp: Lamp) -> None:
        """Create the entity."""
        super().__init__(entry, f"{lamp.id}_blink")
        self._lamp = lamp
        self._attr_device_info = device_link(entry, lamp)

    @property
    @override
    def available(self) -> bool:
        """Whether the lamp answers."""
        return super().available and self._lamp.available

    @override
    async def async_press(self) -> None:
        """Blink."""
        with command_errors():
            await self._lamp.blink()

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the lamp."""
        await super().async_added_to_hass()
        self.async_on_remove(self._lamp.subscribe_status(self._changed))


class ModuleButtonEntity(WagoEntity, ButtonEntity):
    """Looks for lamps."""

    entity_description: ModuleButtonDescription
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        entry: WagoConfigEntry,
        module: Module,
        dali: DaliModule,
        description: ModuleButtonDescription,
    ) -> None:
        """Create the entity."""
        super().__init__(entry, f"{module.id}_{description.key}")
        self.entity_description = description
        self._entry = entry
        self._dali = dali
        self._attr_device_info = device_link(entry, module)

    @override
    async def async_press(self) -> None:
        """Look for lamps."""
        await self.entity_description.press(self.hass, self._entry, self._dali)


class LearnEntity(WagoEntity, ButtonEntity):
    """Measures how long a shutter takes."""

    _attr_translation_key = "learn"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: WagoConfigEntry, shutter: Shutter) -> None:
        """Create the entity."""
        super().__init__(entry, f"{shutter.subentry.subentry_id}_learn")
        self._entry = entry
        self._shutter = shutter
        self._attr_device_info = device_link(entry, shutter.subentry)

    @override
    async def async_press(self) -> None:
        """Start; errors that show up later become a repair issue."""
        if self._shutter.learning or self._shutter.locked:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="already_learning"
                if self._shutter.learning
                else "shutter_locked",
                translation_placeholders={"entity": self._shutter.subentry.title},
            )
        async_start_learning(self.hass, self._entry, self._shutter)
