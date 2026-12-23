"""DALI lamps and groups."""

from collections.abc import Iterable
from typing import Any, override

from wg750xxx.core import DaliModule, Lamp, Module
from wg750xxx.core.dali import Group

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .entity import WagoEntity, command_errors, dali_modules, device_link
from .hub import WagoConfigEntry
from .stored import find_subentry

LEVELS = (1, 254)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities; groups only if they have members."""
    for module, dali in dali_modules(entry.runtime_data):
        async_add_entities(LampEntity(entry, lamp) for lamp in dali.lamps.values())
        async_add_entities(
            GroupEntity(entry, module, dali, group)
            for group in dali.groups
            if group.lamps and find_subentry(entry, module, group) is None
        )
        for group in dali.groups:
            if group.lamps and (subentry := find_subentry(entry, module, group)):
                async_add_entities(
                    [CreatedGroupEntity(entry, dali, group, subentry)],
                    config_subentry_id=subentry.subentry_id,
                )


class DaliLight[T: (Lamp, Group)](WagoEntity, LightEntity):
    """Everything on the DALI bus that has a brightness."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    def __init__(
        self,
        entry: WagoConfigEntry,
        unique_id: str,
        light: T,
        device: DeviceInfo,
        lamps: Iterable[Lamp],
    ) -> None:
        """Create the entity; lamps are all that may belong to it."""
        super().__init__(entry, unique_id)
        self._light = light
        self._possible_lamps = list(lamps)
        self._attr_device_info = device

    @property
    @override
    def available(self) -> bool:
        """Whether at least one lamp answers."""
        return super().available and any(lamp.available for lamp in self._light.lamps)

    @property
    @override
    def is_on(self) -> bool | None:
        """Last known state."""
        return self._light.is_on

    @property
    @override
    def brightness(self) -> int | None:
        """Last known brightness from 1 to 255."""
        level = self._light.level
        return value_to_brightness(LEVELS, level) if level else None

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on, with the last brightness if none is given."""
        with command_errors():
            if ATTR_BRIGHTNESS in kwargs:
                level = round(brightness_to_value(LEVELS, kwargs[ATTR_BRIGHTNESS]))
                await self._light.set_level(level)
            else:
                await self._light.turn_on()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off, within the fade time stored in the lamps."""
        with command_errors():
            await self._light.set_level(0)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the brightness and whether the lamps answer."""
        await super().async_added_to_hass()
        self.async_on_remove(self._light.subscribe(self._changed))
        for lamp in self._possible_lamps:
            self.async_on_remove(lamp.subscribe_status(self._changed))


class LampEntity(DaliLight[Lamp]):
    """A single lamp."""

    _attr_name = None

    def __init__(self, entry: WagoConfigEntry, lamp: Lamp) -> None:
        """Create the entity."""
        super().__init__(entry, lamp.id, lamp, device_link(entry, lamp), [lamp])


class GroupEntity(DaliLight[Group]):
    """A group that was found in the lamps; one command switches all of them."""

    _attr_translation_key = "group"

    def __init__(
        self, entry: WagoConfigEntry, module: Module, dali: DaliModule, group: Group
    ) -> None:
        """Create the entity."""
        unique_id = f"{module.id}_group_{group.number}"
        device = device_link(entry, module)
        super().__init__(entry, unique_id, group, device, dali.lamps.values())
        self._attr_translation_placeholders = {"number": str(group.number)}


class CreatedGroupEntity(DaliLight[Group]):
    """A group created in Home Assistant."""

    _attr_name = None

    def __init__(
        self,
        entry: WagoConfigEntry,
        dali: DaliModule,
        group: Group,
        subentry: ConfigSubentry,
    ) -> None:
        """Create the entity."""
        device = device_link(entry, subentry)
        lamps = dali.lamps.values()
        super().__init__(entry, subentry.subentry_id, group, device, lamps)
