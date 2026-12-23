"""Test the blueprint for buttons that switch and dim a light."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
import shutil
from types import MappingProxyType

from core.dali_simulator import DaliModule
from core.simulator import WagoSimulator
import pytest

from custom_components.wago750.const import DOMAIN
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import SetUp
from .test_entities import wait_for

type Start = Callable[[str], Awaitable[None]]

DIMMER = {"channel": "4:0", "module": 4, "minimum": 4000, "maximum": 28000, "curve": 1}


@pytest.fixture
async def start(
    hass: HomeAssistant,
    dali: DaliModule,
    set_up: SetUp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Start:
    """Return a function that connects the button to a light."""
    blueprints = Path(__file__).parents[1] / "blueprints"

    async def connect(light: str) -> None:
        entry = await set_up(buttons=["1:0", "1:1"], dali=True)
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(DIMMER),
                subentry_type="dimmer",
                title="Vincent",
                unique_id=None,
            ),
        )
        await hass.async_block_till_done()
        registry = er.async_get(hass)
        buttons = [
            registry.async_get_entity_id("event", DOMAIN, f"wago_1_di_{i}_digital_in")
            for i in range(2)
        ]
        shutil.copytree(blueprints, tmp_path / "blueprints")
        monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
        assert await async_setup_component(
            hass,
            "automation",
            {
                "automation": {
                    "alias": "Taster",
                    "use_blueprint": {
                        "path": "wago750/taster_licht.yaml",
                        "input": {
                            "buttons": buttons,
                            "light": light,
                            "interval": 100,
                            "step": 10,
                            "double_tap": [
                                {
                                    "action": "light.turn_on",
                                    "target": {"entity_id": light},
                                    "data": {"brightness_pct": 100},
                                }
                            ],
                        },
                    },
                }
            },
        )
        await hass.async_block_till_done()
        assert hass.states.get("automation.taster").state == "on"

    return connect


async def press(plc: WagoSimulator, seconds: float, button: int = 0) -> None:
    """Press the button."""
    plc.discrete[button] = True
    await asyncio.sleep(seconds)
    plc.discrete[button] = False


async def test_dimmer(hass: HomeAssistant, plc: WagoSimulator, start: Start) -> None:
    """A dimmer is switched, dimmed up and down, and stops with the release."""
    await start("light.vincent")
    await press(plc, 0.1)
    await wait_for(lambda: plc.holding[0] == 28000)
    # A press of medium length, with the other button
    await press(plc, 0.65, button=1)
    await wait_for(lambda: plc.holding[0] == 0)

    # From dark to bright
    await press(plc, 1.25)
    await asyncio.sleep(0.2)
    level = plc.holding[0]
    assert 4000 < level < 24000
    await asyncio.sleep(0.4)
    assert plc.holding[0] == level, "dimming or switching goes on after the release"

    await press(plc, 0.1)
    await asyncio.sleep(0.15)
    await press(plc, 0.1)
    await wait_for(lambda: plc.holding[0] == 28000)
    # From bright to dark
    await press(plc, 1.25)
    await asyncio.sleep(0.2)
    assert 10000 < plc.holding[0] < 28000


async def test_turns_around(
    hass: HomeAssistant, plc: WagoSimulator, start: Start
) -> None:
    """At the ends the direction changes, and the light does not go out."""
    await start("light.vincent")
    plc.discrete[0] = True
    seen: list[int] = []
    async with asyncio.timeout(6):
        while seen.count(28000) < 1 or seen[-1] >= 28000:
            await asyncio.sleep(0.02)
            seen.append(plc.holding[0])
    plc.discrete[0] = False
    lit = seen[next(i for i, value in enumerate(seen) if value) :]
    assert min(lit) > 0


async def test_dali_and_lost_connection(
    hass: HomeAssistant, dali: DaliModule, plc: WagoSimulator, start: Start
) -> None:
    """A lamp is dimmed; dimming ends with the connection and does not start again."""
    await start("light.dali_lamp_6")
    plc.discrete[0] = True
    await wait_for(lambda: dali.lamps[6].level > 40)
    # The button is released while nobody can see it
    await plc.stop()
    plc.discrete[0] = False
    await wait_for(lambda: hass.states.get("light.dali_lamp_6").state == "unavailable")
    level = dali.lamps[6].level
    await plc.start()
    await wait_for(lambda: hass.states.get("light.dali_lamp_6").state == "on")
    await asyncio.sleep(0.5)
    assert dali.lamps[6].level == level
