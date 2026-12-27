"""Common parts of everything at a digital output."""

from collections.abc import Generator
from typing import Any

from wg750xxx.core import DigitalOutput

from homeassistant.const import Platform

from .channel_types import platform_of
from .entity import ChannelEntity, channels_of, command_errors
from .hub import WagoConfigEntry


def outputs_of(entry: WagoConfigEntry, platform: Platform) -> Generator[DigitalOutput]:
    """Return the digital outputs whose type belongs to a platform."""
    for module, channel in channels_of(entry.runtime_data, DigitalOutput):
        if platform_of(entry, module, channel) is platform:
            yield channel


class OutputEntity(ChannelEntity[DigitalOutput]):
    """Digital output."""

    @property
    def is_on(self) -> bool:
        """Last known state."""
        return self._channel.value

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on."""
        await self._write(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off."""
        await self._write(False)

    async def _write(self, value: bool) -> None:
        """Set the output."""
        with command_errors():
            await self._channel.write(value)
