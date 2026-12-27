"""Valves at digital outputs."""

from typing import override

from homeassistant.components.valve import ValveEntity, ValveEntityFeature
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .hub import WagoConfigEntry
from .outputs import OutputEntity, outputs_of


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    async_add_entities(
        OutputValve(entry, channel) for channel in outputs_of(entry, Platform.VALVE)
    )


class OutputValve(OutputEntity, ValveEntity):
    """Valve that is open while the output is on."""

    _attr_reports_position = False
    _attr_supported_features = ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE

    @property
    @override
    def is_closed(self) -> bool:
        """Last known state."""
        return not self._channel.value

    @override
    async def async_open_valve(self) -> None:
        """Switch on."""
        await self._write(True)

    @override
    async def async_close_valve(self) -> None:
        """Switch off."""
        await self._write(False)
