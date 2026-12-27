"""DALI lamps and groups, dimmers at analog outputs and lights at digital outputs."""

from collections.abc import Iterable
from typing import Any, override

from wg750xxx.core import AnalogOutput, DaliModule, Lamp, Module
from wg750xxx.core.dali import Group

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .const import SUBENTRY_DIMMER
from .dimmers import to_brightness, to_raw
from .entity import WagoEntity, channels_of, command_errors, dali_modules, device_link
from .hub import WagoConfigEntry
from .outputs import OutputEntity, outputs_of
from .readings import find_reading
from .stored import find_subentry

LEVELS = (1, 254)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities; groups only if they have members."""
    for module, channel in channels_of(entry.runtime_data, AnalogOutput):
        if dimmer := find_reading(entry, module, channel, SUBENTRY_DIMMER):
            async_add_entities(
                [DimmerEntity(entry, channel, dimmer)],
                config_subentry_id=dimmer.subentry_id,
            )
    async_add_entities(
        OutputLight(entry, channel) for channel in outputs_of(entry, Platform.LIGHT)
    )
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
        self.light: T = light
        self._possible_lamps = list(lamps)
        self._attr_device_info = device

    @property
    @override
    def available(self) -> bool:
        """Whether at least one lamp answers."""
        return super().available and any(lamp.available for lamp in self.light.lamps)

    @property
    @override
    def is_on(self) -> bool | None:
        """Last known state."""
        return self.light.is_on

    @property
    @override
    def brightness(self) -> int | None:
        """Last known brightness from 1 to 255."""
        level = self.light.level
        return value_to_brightness(LEVELS, level) if level else None

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on, with the last brightness if none is given."""
        with command_errors():
            if ATTR_BRIGHTNESS in kwargs:
                level = round(brightness_to_value(LEVELS, kwargs[ATTR_BRIGHTNESS]))
                await self.light.set_level(level)
            else:
                await self.light.turn_on()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off, within the fade time stored in the lamps."""
        with command_errors():
            await self.light.set_level(0)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the brightness and whether the lamps answer."""
        await super().async_added_to_hass()
        self.async_on_remove(self.light.subscribe(self._changed))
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


class DimmerEntity(WagoEntity, LightEntity):
    """Dimmer at an analog output."""

    _attr_name = None
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    def __init__(
        self, entry: WagoConfigEntry, channel: AnalogOutput, subentry: ConfigSubentry
    ) -> None:
        """Create the entity."""
        super().__init__(entry, subentry.subentry_id)
        self._channel = channel
        self._data = dict(subentry.data)
        self._attr_device_info = device_link(entry, subentry)
        self._last_on = self.brightness or 255

    @property
    @override
    def is_on(self) -> bool:
        """Last known state."""
        return self._channel.value > 0

    @property
    @override
    def brightness(self) -> int:
        """Last known brightness."""
        return to_brightness(self._channel.value, self._data)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on, with the last brightness if none is given."""
        await self._write(
            to_raw(kwargs.get(ATTR_BRIGHTNESS, self._last_on), self._data)
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off."""
        await self._write(0)

    async def _write(self, value: int) -> None:
        """Set the output; the channel reports the change."""
        with command_errors():
            await self._channel.write(value)

    @callback
    @override
    def _changed(self, *_: Any) -> None:
        """Remember the brightness for the next time and show the new state."""
        self._last_on = self.brightness or self._last_on
        super()._changed()

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the output, which others may change as well."""
        await super().async_added_to_hass()
        self.async_on_remove(self._channel.subscribe(self._changed))


class OutputLight(OutputEntity, LightEntity):
    """Light that can only be switched on and off."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}
