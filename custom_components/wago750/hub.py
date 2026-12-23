"""Connection between a config entry and the hub of the library."""

from collections.abc import Iterable
from typing import Any

from wg750xxx.core import Channel, Hub, Module
from wg750xxx.HubConfig import HubConfig
from wg750xxx.modules.ChannelConfig import ChannelConfig
from wg750xxx.modules.ModuleConfig import ModuleConfig

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT

from .const import (
    CONF_BUTTONS,
    CONF_CHANNEL,
    CONF_IMMEDIATE,
    CONF_INVERTED,
    CONF_MODULES,
    SUBENTRY_DIMMER,
    UPDATE_INTERVAL,
)

type WagoConfigEntry = ConfigEntry[Hub]


def input_key(module: Module, channel: Channel) -> str:
    """Return how a digital input is stored in the options."""
    return f"{module.index}:{channel.config.index}"


def describe_modules(hub: Hub) -> list[dict[str, Any]]:
    """Return what the ids of the entities depend on: type and size of all modules."""
    return [
        {"type": module.type.name, "size": sum(module.type.sizes.values())}
        for module in hub.modules
    ]


async def async_read_modules(host: str, port: int) -> list[dict[str, Any]]:
    """Connect once and find the modules. Only reads and does not use DALI."""
    async with Hub(HubConfig(host=host, port=port)) as hub:
        return describe_modules(hub)


def create_hub(entry: WagoConfigEntry) -> Hub:
    """Create the hub for a config entry."""
    buttons, immediate, inverted = (
        _by_module(entry.options.get(key, []))
        for key in (CONF_BUTTONS, CONF_IMMEDIATE, CONF_INVERTED)
    )
    dimmers = _by_module(
        subentry.data[CONF_CHANNEL]
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_DIMMER
    )
    return Hub(
        HubConfig(
            host=entry.data[CONF_HOST],
            port=entry.data[CONF_PORT],
            update_interval=UPDATE_INTERVAL,
            modules=[
                ModuleConfig(
                    name=module["type"],
                    type=module["type"],
                    channels=_input_configs(
                        buttons.get(index, set()),
                        immediate.get(index, set()),
                        inverted.get(index, set()),
                    )
                    + _output_configs(dimmers.get(index, set())),
                )
                for index, module in enumerate(entry.data[CONF_MODULES])
            ],
        )
    )


def _by_module(keys: Iterable[str]) -> dict[int, set[int]]:
    """Order the stored inputs by their module."""
    result: dict[int, set[int]] = {}
    for key in keys:
        module, channel = map(int, key.split(":"))
        result.setdefault(module, set()).add(channel)
    return result


def _input_configs(
    buttons: set[int], immediate: set[int], inverted: set[int]
) -> list[ChannelConfig]:
    """Configure the inputs of a module up to the last one with a setting."""
    return [
        ChannelConfig(
            type="Digital In",
            device_class="event_button" if index in buttons else None,
            double_tap=index not in buttons & immediate,
            inverted=index in inverted,
        )
        for index in range(max(buttons | inverted, default=-1) + 1)
    ]


def _output_configs(dimmers: set[int]) -> list[ChannelConfig]:
    """Configure the analog outputs of a module up to the last dimmer.

    Dimmers report every change at once instead of once a second.
    """
    return [
        ChannelConfig(type="Int16 Out", update_interval=0)
        for _ in range(max(dimmers, default=-1) + 1)
    ]
