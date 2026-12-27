"""Dimmers controlled by an analog output, for example with 0 to 10 V."""

from collections.abc import Mapping
import math
from typing import Any

import probatio
from wg750xxx.core import AnalogOutput

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from .const import CONF_CHANNEL, SUBENTRY_DIMMER
from .entity import channels_of
from .hub import WagoConfigEntry, input_key
from .readings import CONF_MODULE, FULL_SCALE, find_reading

CONF_CURVE = "curve"
CONF_MAXIMUM = "maximum"
CONF_MINIMUM = "minimum"

DEFAULTS = {CONF_MINIMUM: 4000, CONF_MAXIMUM: 28000, CONF_CURVE: 30}


def to_raw(brightness: int, data: Mapping[str, Any]) -> int:
    """Convert a brightness from 1 to 255; the light never goes out at a low one.

    With a curve of 1 the output rises evenly. The higher it is, the finer are the steps of
    dark light, to which the eye is more sensitive.
    """
    share = brightness / 255
    curve = data[CONF_CURVE]
    if curve != 1:
        share = (curve**share - 1) / (curve - 1)
    low, high = data[CONF_MINIMUM], data[CONF_MAXIMUM]
    return max(1, math.floor(low + share * (high - low)))


def to_brightness(raw: int, data: Mapping[str, Any]) -> int:
    """Convert the number of the module to a brightness from 0 to 255."""
    if raw <= 0:
        return 0
    low, high = data[CONF_MINIMUM], data[CONF_MAXIMUM]
    share = min(max((raw - low) / (high - low), 0), 1)
    curve = data[CONF_CURVE]
    if curve != 1:
        share = math.log(1 + share * (curve - 1), curve)
    return max(1, round(share * 255))


def number_field(minimum: float, maximum: float, step: float) -> NumberSelector:
    """Return a field for a number."""
    return NumberSelector(
        NumberSelectorConfig(
            mode=NumberSelectorMode.BOX, min=minimum, max=maximum, step=step
        )
    )


class DimmerFlow(ConfigSubentryFlow):
    """Add or change a dimmer. The output is not changed by this."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add one."""
        return self._edit("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change one."""
        return self._edit("reconfigure", user_input)

    def _edit(self, step: str, user_input: dict[str, Any] | None) -> SubentryFlowResult:
        """Ask for everything and store it."""
        entry: WagoConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        old = None
        values: dict[str, Any] = user_input or DEFAULTS
        if self.source == SOURCE_RECONFIGURE:
            old = self._get_reconfigure_subentry()
            values = user_input or {CONF_NAME: old.title, **old.data}
        modules = {
            input_key(module, channel): (module, channel)
            for module, channel in channels_of(entry.runtime_data, AnalogOutput)
            if (found := find_reading(entry, module, channel, SUBENTRY_DIMMER)) is None
            or (old and found.subentry_id == old.subentry_id)
        }
        if not modules:
            return self.async_abort(reason="no_channel")

        errors: dict[str, str] = {}
        if user_input is not None:
            data = dict(user_input)
            title = data.pop(CONF_NAME).strip()
            if not title:
                errors[CONF_NAME] = "no_name"
            elif data[CONF_MINIMUM] >= data[CONF_MAXIMUM]:
                errors[CONF_MAXIMUM] = "too_small"
            else:
                data[CONF_MODULE] = modules[data[CONF_CHANNEL]][0].index
                if old is not None:
                    return self.async_update_and_abort(
                        entry, old, title=title, data=data
                    )
                return self.async_create_entry(title=title, data=data)

        schema = probatio.Schema(
            {
                probatio.Required(CONF_NAME): TextSelector(),
                probatio.Required(CONF_CHANNEL): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(
                                value=key,
                                label=f"{module.index} ({module.type.name}): "
                                f"{channel.config.index}",
                            )
                            for key, (module, channel) in modules.items()
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Required(CONF_MINIMUM): number_field(0, FULL_SCALE, 1),
                probatio.Required(CONF_MAXIMUM): number_field(1, FULL_SCALE, 1),
                probatio.Required(CONF_CURVE): number_field(1, 1000, 0.1),
            }
        )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(schema, values),
            errors=errors,
        )
