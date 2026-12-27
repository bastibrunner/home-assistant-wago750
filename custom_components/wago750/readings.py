"""Readings: analog inputs and counters with a name, a unit and a scale."""

from dataclasses import dataclass
from typing import Any

import probatio
from wg750xxx.core import AnalogInput, Channel, Counter, Hub, Module

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_NAME,
    LIGHT_LUX,
    PERCENTAGE,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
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

from .const import CONF_CHANNEL, DOMAIN, SUBENTRY_READING
from .entity import channels_of
from .hub import WagoConfigEntry, input_key

CONF_FACTOR = "factor"
CONF_HIGH = "high"
CONF_LOW = "low"
CONF_MODULE = "module"
CONF_QUANTITY = "quantity"
CONF_SIGNAL = "signal"

# A fixed amount for every digit or pulse
SIGNAL_STEP = "step"
# 0 to 10 V, 0 to 20 mA or 4 to 20 mA, as far as it is the whole range of the module
SIGNAL_FULL = "full"
# 4 to 20 mA at a module for 0 to 20 mA
SIGNAL_LIVE_ZERO = "live_zero"

# Number of the module at the upper end, for example at 10 V
FULL_SCALE = 32760
# Digits at the lower and the upper end
RAW_RANGES = {
    SIGNAL_FULL: (0, FULL_SCALE),
    SIGNAL_LIVE_ZERO: (FULL_SCALE * 4 / 20, FULL_SCALE),
}
# Below 3.6 mA the wire is broken or the sensor is defective
BROKEN_WIRE = FULL_SCALE * 3.6 / 20

# Usual temperature per digit. It depends on the type of sensor set in the module, which can
# not be read, so this is only a suggestion.
SUGGESTED_FACTORS = {"451": 0.01, "460": 0.1, "461": 0.1, "469": 0.1, "481": 0.1}


@dataclass(frozen=True)
class Quantity:
    """What is measured."""

    device_class: SensorDeviceClass | None = None
    unit: str | None = None
    # Only a counter can measure an amount, and nothing else
    counted: bool | None = False


QUANTITIES = {
    "temperature": Quantity(SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
    "humidity": Quantity(SensorDeviceClass.HUMIDITY, PERCENTAGE),
    "current": Quantity(SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE),
    "voltage": Quantity(SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT),
    "power": Quantity(SensorDeviceClass.POWER, UnitOfPower.WATT),
    "pressure": Quantity(SensorDeviceClass.PRESSURE, UnitOfPressure.BAR),
    "illuminance": Quantity(SensorDeviceClass.ILLUMINANCE, LIGHT_LUX),
    "water": Quantity(SensorDeviceClass.WATER, UnitOfVolume.LITERS, counted=True),
    "gas": Quantity(SensorDeviceClass.GAS, UnitOfVolume.CUBIC_METERS, counted=True),
    "energy": Quantity(
        SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, counted=True
    ),
    "other": Quantity(counted=None),
}


def find_reading(
    entry: WagoConfigEntry,
    module: Module,
    channel: Channel,
    kind: str = SUBENTRY_READING,
) -> ConfigSubentry | None:
    """Return the reading or dimmer of a channel, None if it only has its raw value."""
    key = input_key(module, channel)
    for subentry in entry.subentries.values():
        if subentry.subentry_type == kind and subentry.data[CONF_CHANNEL] == key:
            return subentry
    return None


def convert(raw: int, data: dict[str, Any], *, counter: bool = False) -> float | None:
    """Convert the number of the module, None if it can not be valid or has no scale."""
    if (signal := data.get(CONF_SIGNAL)) is None:
        return None
    if signal == SIGNAL_STEP:
        factor = data[CONF_FACTOR]
        # A counter running backwards from 0 continues at the upper end
        if counter and factor < 0 and raw >= 1 << 31:
            raw -= 1 << 32
        return round(raw * factor, 6)
    if signal == SIGNAL_LIVE_ZERO and raw < BROKEN_WIRE:
        return None
    start, end = RAW_RANGES[signal]
    low, high = data[CONF_LOW], data[CONF_HIGH]
    return round(low + (raw - start) * (high - low) / (end - start), 6)


def _sources(hub: Hub) -> dict[str, tuple[Module, AnalogInput | Counter]]:
    """Return everything that can be a reading."""
    result: dict[str, tuple[Module, AnalogInput | Counter]] = {}
    for module, analog in channels_of(hub, AnalogInput):
        result[input_key(module, analog)] = (module, analog)
    for module, counter in channels_of(hub, Counter):
        result[input_key(module, counter)] = (module, counter)
    return result


def any_number_field() -> NumberSelector:
    """Return a field for any number."""
    return NumberSelector(NumberSelectorConfig(mode=NumberSelectorMode.BOX, step="any"))


@callback
def async_check_scales(hass: HomeAssistant, entry: WagoConfigEntry) -> None:
    """Tell the user which readings have no value, as their type was only chosen."""
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_READING:
            continue
        issue_id = f"no_scale_{subentry.subentry_id}"
        if CONF_SIGNAL in subentry.data:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
        else:
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="no_scale",
                translation_placeholders={"name": subentry.title},
            )


class ReadingFlow(ConfigSubentryFlow):
    """Add or change a reading. Nothing is written to the coupler."""

    def __init__(self) -> None:
        """Start without any input."""
        self._data: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add one."""
        return self._choose("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change one."""
        return self._choose("reconfigure", user_input)

    def _choose(
        self, step: str, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Ask for the channel and what is connected to it."""
        entry: WagoConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        old = None
        values = user_input
        if self.source == SOURCE_RECONFIGURE:
            old = self._get_reconfigure_subentry()
            values = values or {CONF_NAME: old.title, **old.data}
        sources = {
            key: (module, channel)
            for key, (module, channel) in _sources(entry.runtime_data).items()
            if (found := find_reading(entry, module, channel)) is None
            or (old and found.subentry_id == old.subentry_id)
        }
        if not sources:
            return self.async_abort(reason="no_channel")

        errors: dict[str, str] = {}
        if user_input is not None:
            name = user_input[CONF_NAME].strip()
            counted = QUANTITIES[user_input[CONF_QUANTITY]].counted
            is_counter = isinstance(sources[user_input[CONF_CHANNEL]][1], Counter)
            if not name:
                errors[CONF_NAME] = "no_name"
            elif counted is not None and counted != is_counter:
                errors[CONF_QUANTITY] = "needs_counter" if counted else "no_counter"
            elif is_counter and user_input[CONF_SIGNAL] != SIGNAL_STEP:
                errors[CONF_SIGNAL] = "counter_signal"
            else:
                self._data = {**user_input, CONF_NAME: name}
                if user_input[CONF_SIGNAL] == SIGNAL_STEP:
                    return self._scale("step", None)
                return self._scale("range", None)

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
                            for key, (module, channel) in sources.items()
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Required(CONF_QUANTITY): SelectSelector(
                    SelectSelectorConfig(
                        options=list(QUANTITIES),
                        translation_key="quantity",
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Required(CONF_SIGNAL): SelectSelector(
                    SelectSelectorConfig(
                        options=[SIGNAL_STEP, *RAW_RANGES], translation_key="signal"
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(schema, values),
            errors=errors,
            last_step=False,
        )

    async def async_step_step(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for the amount per digit or pulse."""
        return self._scale("step", user_input)

    async def async_step_range(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for the values at both ends of the signal."""
        return self._scale("range", user_input)

    def _scale(
        self, step: str, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Ask for the scale and finish."""
        entry: WagoConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        source = _sources(entry.runtime_data).get(self._data[CONF_CHANNEL])
        if source is None:
            return self.async_abort(reason="no_channel")
        module, channel = source
        fields = (CONF_FACTOR,) if step == "step" else (CONF_LOW, CONF_HIGH)

        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_FACTOR) == 0:
                errors[CONF_FACTOR] = "zero"
            elif step == "range" and user_input[CONF_LOW] == user_input[CONF_HIGH]:
                errors[CONF_HIGH] = "same"
            else:
                return self._finish(entry, module, user_input)

        values = user_input
        if values is None:
            values = {CONF_FACTOR: SUGGESTED_FACTORS.get(module.type.name, 1)}
            if self.source == SOURCE_RECONFIGURE:
                values |= self._get_reconfigure_subentry().data
        schema = probatio.Schema(
            {probatio.Required(key): any_number_field() for key in fields}
        )
        quantity = QUANTITIES[self._data[CONF_QUANTITY]]
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(schema, values),
            errors=errors,
            description_placeholders={
                "raw": str(channel.value),
                "unit": quantity.unit or "–",
            },
            last_step=True,
        )

    def _finish(
        self, entry: WagoConfigEntry, module: Module, scale: dict[str, Any]
    ) -> SubentryFlowResult:
        """Store the reading."""
        data = {**self._data, **scale, CONF_MODULE: module.index}
        title = data.pop(CONF_NAME)
        if self.source == SOURCE_RECONFIGURE:
            subentry = self._get_reconfigure_subentry()
            return self.async_update_and_abort(entry, subentry, title=title, data=data)
        return self.async_create_entry(title=title, data=data)
