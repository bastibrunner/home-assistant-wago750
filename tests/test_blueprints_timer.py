"""Test the blueprints that work together with timers, the night mode and shutters."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
import shutil
from types import MappingProxyType
from typing import Any

from core.simulator import WagoSimulator
import pytest

from custom_components.wago750 import shutters
from custom_components.wago750.const import DOMAIN
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import SetUp
from .test_blueprint import DIMMER, press
from .test_entities import wait_for

type Start = Callable[..., Awaitable[None]]

LIGHT = "light.flur"
MOTION = "binary_sensor.motion"
TIMER = "timer.flur"
FULL = 28000
NIGHT = 4000 + 0.2 * 24000


@pytest.fixture
async def start(
    hass: HomeAssistant, set_up: SetUp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Start:
    """Return a function that creates automations; {buttons} are two buttons."""

    async def create(*automations: tuple[str, dict[str, Any]]) -> None:
        entry = await set_up(buttons=["1:0", "1:1"])
        for kind, title, data in (
            ("dimmer", "Flur", DIMMER),
            (
                "shutter",
                "Tuer",
                {
                    "up": "2:1",
                    "down": "2:2",
                    "module": 2,
                    "up_time": 1,
                    "down_time": 1,
                    "contact": "binary_sensor.door",
                },
            ),
        ):
            hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(data),
                    subentry_type=kind,
                    title=title,
                    unique_id=None,
                ),
            )
            await hass.async_block_till_done()
        registry = er.async_get(hass)
        buttons = [
            registry.async_get_entity_id("event", DOMAIN, f"wago_1_di_{i}_digital_in")
            for i in range(2)
        ]
        shutil.copytree(
            Path(__file__).parents[1] / "blueprints", tmp_path / "blueprints"
        )
        monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
        hass.states.async_set(MOTION, "off")
        hass.states.async_set("binary_sensor.door", "off")
        assert await async_setup_component(hass, "homeassistant", {})
        assert await async_setup_component(hass, "timer", {"timer": {"flur": {}}})
        assert await async_setup_component(
            hass, "input_boolean", {"input_boolean": {"night": {}, "memory": {}}}
        )
        assert await async_setup_component(
            hass,
            "automation",
            {
                "automation": [
                    {
                        "alias": name,
                        "use_blueprint": {
                            "path": f"wago750/{name}.yaml",
                            "input": {
                                key: buttons if value == "{buttons}" else value
                                for key, value in inputs.items()
                            },
                        },
                    }
                    for name, inputs in automations
                ]
            },
        )
        await hass.async_block_till_done()
        for name, _ in automations:
            assert hass.states.get(f"automation.{name}").state == "on"

    return create


def is_on(hass: HomeAssistant, entity_id: str = LIGHT) -> bool:
    """Whether the light is on or the timer runs."""
    return hass.states.get(entity_id).state in ("on", "active")


async def double_press(plc: WagoSimulator) -> None:
    """Press twice."""
    await press(plc, 0.1)
    await asyncio.sleep(0.15)
    await press(plc, 0.1)


async def move(hass: HomeAssistant) -> None:
    """Report a motion."""
    hass.states.async_set(MOTION, "on")
    await hass.async_block_till_done()
    hass.states.async_set(MOTION, "off")
    await asyncio.sleep(0.1)


async def test_cellar(hass: HomeAssistant, plc: WagoSimulator, start: Start) -> None:
    """Short is on for a time, double on for good, long is off."""
    await start(
        (
            "taster_licht_timer",
            {
                "buttons": "{buttons}",
                "light": LIGHT,
                "timer": TIMER,
                "duration": {"seconds": 4},
            },
        )
    )
    # Home Assistant cuts off the fraction of a second, so a timer may be 1 s shorter
    await press(plc, 0.1)
    await wait_for(lambda: is_on(hass) and is_on(hass, TIMER))
    first = hass.states.get(TIMER).attributes["finishes_at"]
    await asyncio.sleep(1.1)
    await press(plc, 0.1, button=1)
    await wait_for(lambda: hass.states.get(TIMER).attributes["finishes_at"] > first)
    async with asyncio.timeout(6):
        while is_on(hass):
            await asyncio.sleep(0.05)

    await press(plc, 0.1)
    await wait_for(lambda: is_on(hass, TIMER))
    await double_press(plc)
    await wait_for(lambda: not is_on(hass, TIMER))
    await asyncio.sleep(4.2)
    assert is_on(hass)
    await press(plc, 1)
    await wait_for(lambda: not is_on(hass))


async def test_motion(hass: HomeAssistant, plc: WagoSimulator, start: Start) -> None:
    """A motion switches on for a time, a button makes it permanent."""
    await start(
        (
            "bewegung_licht",
            {
                "sensors": [MOTION],
                "light": LIGHT,
                "timer": TIMER,
                "duration": {"seconds": 4},
                "night": "input_boolean.night",
                "dark": [
                    {"condition": "state", "entity_id": "sun.sun", "state": "below"}
                ],
            },
        ),
        (
            "taster_licht",
            {
                "buttons": "{buttons}",
                "light": LIGHT,
                "motion_timer": TIMER,
                "night": "input_boolean.night",
                "on_brightness": 100,
            },
        ),
    )
    hass.states.async_set("sun.sun", "above")
    await move(hass)
    assert not is_on(hass)
    hass.states.async_set("sun.sun", "below")
    await move(hass)
    assert plc.holding[0] == FULL
    # It stays on while there is a motion and goes off afterwards
    hass.states.async_set(MOTION, "on")
    await asyncio.sleep(4.5)
    assert is_on(hass)
    hass.states.async_set(MOTION, "off")
    async with asyncio.timeout(6):
        while is_on(hass):
            await asyncio.sleep(0.05)

    await move(hass)
    assert is_on(hass, TIMER)
    await press(plc, 0.1)
    await wait_for(lambda: not is_on(hass, TIMER))
    await asyncio.sleep(0.2)
    assert is_on(hass)
    # Switched on by the button, so a motion changes nothing
    await move(hass)
    assert not is_on(hass, TIMER)
    await press(plc, 0.1)
    await wait_for(lambda: not is_on(hass))

    # At night both are darker
    await hass.services.async_call(
        "input_boolean", "turn_on", {"entity_id": "input_boolean.night"}, blocking=True
    )
    await move(hass)
    assert plc.holding[0] == pytest.approx(NIGHT, abs=100)
    await hass.services.async_call(
        "light", "turn_off", {"entity_id": LIGHT}, blocking=True
    )
    await wait_for(lambda: not is_on(hass, TIMER))
    await press(plc, 0.1)
    await wait_for(is_night := lambda: abs(plc.holding[0] - NIGHT) < 100)
    assert is_night()
    await double_press(plc)
    await wait_for(lambda: plc.holding[0] == FULL)


async def test_alternating(
    hass: HomeAssistant, plc: WagoSimulator, start: Start
) -> None:
    """With a memory every holding turns the direction around, until the light was off."""
    await start(
        (
            "taster_licht",
            {
                "buttons": "{buttons}",
                "light": LIGHT,
                "memory": "input_boolean.memory",
                "interval": 100,
                "step": 5,
            },
        )
    )

    async def hold() -> int:
        before = plc.holding[0]
        await press(plc, 1.2)
        await asyncio.sleep(0.3)
        return plc.holding[0] - before

    async def set_light(percent: int) -> None:
        await hass.services.async_call(
            "light",
            "turn_on" if percent else "turn_off",
            {"entity_id": LIGHT} | ({"brightness_pct": percent} if percent else {}),
            blocking=True,
        )

    await set_light(50)
    assert await hold() > 0
    assert await hold() < 0
    assert await hold() > 0
    await set_light(0)
    # Over the limit it gets darker first, and the memory is outdated
    await set_light(80)
    assert await hold() < 0
    await set_light(0)
    await set_light(70)
    assert await hold() > 0


async def test_shutter(
    hass: HomeAssistant,
    plc: WagoSimulator,
    start: Start,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The button drives, stops and turns around, even with an open door."""
    monkeypatch.setattr(shutters, "OVERRUN", 0.1)
    await start(("taster_rollo", {"buttons": "{buttons}", "shutters": ["cover.tuer"]}))
    hass.states.async_set("binary_sensor.door", "on")
    relays = {"up": [False, True, False, False], "down": [False, False, True, False]}
    # Nothing is known at first; the last direction counts as up
    await press(plc, 0.1)
    await wait_for(lambda: plc.coils == relays["down"])
    await press(plc, 0.1)
    await wait_for(lambda: not any(plc.coils))
    await press(plc, 0.1)
    await wait_for(lambda: plc.coils == relays["up"])
    await wait_for(lambda: hass.states.get("cover.tuer").state == "open")
    await wait_for(lambda: not any(plc.coils))
    # A long press counts once
    await press(plc, 1)
    await asyncio.sleep(0.1)
    assert plc.coils == relays["down"]
    await wait_for(lambda: hass.states.get("cover.tuer").state == "closed")
    await press(plc, 0.1)
    await wait_for(lambda: plc.coils == relays["up"])
