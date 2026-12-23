"""Run the integration against the simulated coupler of the library."""

from collections.abc import AsyncGenerator, Awaitable, Callable
import os
from pathlib import Path
import sys
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

LIBRARY = Path(
    os.environ.get("WAGO750_LIBRARY", Path(__file__).parents[2] / "python-wago750")
)
sys.path.append(str(LIBRARY / "tests"))

from core.dali_simulator import DaliModule, Lamp  # noqa: E402
from core.simulator import DI4, DO4, WagoSimulator  # noqa: E402

from custom_components.wago750.const import (  # noqa: E402
    CONF_BUTTONS,
    CONF_DALI,
    CONF_MODULES,
    DOMAIN,
)

type SetUp = Callable[..., Awaitable[MockConfigEntry]]

# Positions on the bus: 1 to 6, the coupler is 0
MODULES = (DI4, DO4, 459, 559, 404, 641)
STORED_MODULES = [
    {"type": "352", "size": 0},
    {"type": "DI", "size": 4},
    {"type": "DO", "size": 4},
    {"type": "459", "size": 4},
    {"type": "559", "size": 4},
    {"type": "404", "size": 6},
    {"type": "641", "size": 6},
]


@pytest.fixture(autouse=True)
def prepare(
    enable_custom_integrations: None,
    socket_enabled: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Load the integration, allow the simulator and shorten waiting times."""
    monkeypatch.setattr("custom_components.wago750.hub.UPDATE_INTERVAL", 10)
    monkeypatch.setattr("wg750xxx.core.dali.bus.DaliBus.ANSWER_TIMEOUT", 0.05)


@pytest.fixture
async def plc() -> AsyncGenerator[WagoSimulator]:
    """Start a coupler."""
    async with WagoSimulator.with_modules(*MODULES) as simulator:
        yield simulator


@pytest.fixture
def dali(plc: WagoSimulator) -> DaliModule:
    """Connect two lamps, both in group 2 and scene 3, behind 459/404 and 559/404."""
    module = DaliModule(plc, inputs=4 + 3, holding=4 + 3)
    module.lamps = {
        5: Lamp(level=100, groups={2}, scenes=[255] * 3 + [80] + [255] * 12),
        6: Lamp(groups={2}, scenes=[255] * 3 + [0] + [255] * 12, failure=True),
    }
    return module


@pytest.fixture
async def set_up(hass: HomeAssistant, plc: WagoSimulator) -> AsyncGenerator[SetUp]:
    """Return a function that adds the coupler; removes it at the end."""
    entries = []

    async def add(
        *,
        buttons: list[str] | None = None,
        dali: bool = False,
        options: dict[str, Any] | None = None,
        **data: Any,
    ) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="WAGO",
            entry_id="wago",
            data={
                CONF_HOST: "127.0.0.1",
                CONF_PORT: plc.port,
                CONF_MODULES: STORED_MODULES,
                **data,
            },
            options={CONF_BUTTONS: buttons or [], CONF_DALI: dali, **(options or {})},
        )
        entry.add_to_hass(hass)
        entries.append(entry)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    yield add
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
