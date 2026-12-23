"""Test dimmers at analog outputs."""

import math
from typing import Any

from core.simulator import WagoSimulator
import pytest

from custom_components.wago750.const import DOMAIN
from custom_components.wago750.dimmers import to_brightness, to_raw
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from .conftest import SetUp
from .test_entities import wait_for

WRITE_FUNCTIONS = (5, 6, 15, 16)
# Lowest and highest number and base of the curves used in OpenHAB
CURVES = [(4000, 28000, 30), (8000, 28000, 30), (20000, 28000, 30), (12000, 28000, 8)]


def settings(minimum: int, maximum: int, curve: float) -> dict[str, float]:
    """Return the settings of a dimmer."""
    return {"minimum": minimum, "maximum": maximum, "curve": curve}


@pytest.mark.parametrize("curve", [*CURVES, (0, 32760, 1)])
def test_conversion(curve: tuple[int, int, float]) -> None:
    """The curve is the one of OpenHAB and can be reversed for every brightness."""
    data = settings(*curve)
    low, high, base = curve
    assert to_raw(255, data) == high
    assert to_brightness(0, data) == 0
    for brightness in range(1, 256):
        raw = to_raw(brightness, data)
        assert raw > 0
        assert to_brightness(raw, data) == brightness
        if base != 1:
            share = (math.pow(base, brightness / 255) - 1) / (base - 1)
            assert raw == pytest.approx(share * (high - low) + low, abs=1)
    # Numbers of other programs outside the range
    assert to_brightness(1, data) == 1
    assert to_brightness(32767, data) == 255


async def test_dimmer(hass: HomeAssistant, plc: WagoSimulator, set_up: SetUp) -> None:
    """A dimmer replaces the number, switches the output and follows it."""
    entry = await set_up()
    registry = er.async_get(hass)
    number = ("number", DOMAIN, "wago_4_559_2_int16_out")
    assert registry.async_get_entity_id(*number)
    flows = hass.config_entries.subentries
    flow = await flows.async_init(
        (entry.entry_id, "dimmer"), context={"source": SOURCE_USER}
    )
    data = {"name": "Terrasse", "channel": "4:2"}
    flow = await flows.async_configure(
        flow["flow_id"], {**data, **settings(28000, 20000, 30)}
    )
    assert flow["errors"] == {"maximum": "too_small"}
    flow = await flows.async_configure(
        flow["flow_id"], {**data, **settings(20000, 28000, 30)}
    )
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert not registry.async_get_entity_id(*number)
    assert not [r for r in plc.requests if r[0] in WRITE_FUNCTIONS]

    async def call(service: str, **data: Any) -> None:
        data["entity_id"] = "light.terrasse"
        await hass.services.async_call("light", service, data, blocking=True)

    def brightness() -> int | None:
        return hass.states.get("light.terrasse").attributes["brightness"]

    assert hass.states.get("light.terrasse").state == "off"
    await call("turn_on")
    assert plc.holding[:4] == [0, 0, 28000, 0]
    await call("turn_on", brightness=100)
    # Shown at once in spite of the quick succession
    assert brightness() == 100
    await call("turn_off")
    assert plc.holding[2] == 0
    assert hass.states.get("light.terrasse").state == "off"
    await call("turn_on")
    assert brightness() == 100
    # Another program sets a value that was reported less than a second ago
    plc.holding[2] = 28000
    await wait_for(lambda: brightness() == 255)

    (subentry_id,) = entry.subentries
    flow = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    flow = await flows.async_configure(
        flow["flow_id"], {**data, **settings(4000, 30000, 8)}
    )
    assert flow["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    await call("turn_on", brightness=255)
    assert plc.holding[2] == 30000

    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert registry.async_get_entity_id(*number)
    assert plc.holding[2] == 30000
