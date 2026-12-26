"""Setup in the user interface."""

import logging
from typing import Any, override

import probatio
from wg750xxx.core import DigitalInput, DiscoveryError, ModbusError

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TimeSelector,
)

from .const import (
    CONF_AUTO_LEARN,
    CONF_BUTTONS,
    CONF_DALI,
    CONF_FROM,
    CONF_IMMEDIATE,
    CONF_INVERTED,
    CONF_MODULES,
    CONF_PERSONS,
    CONF_TO,
    DOMAIN,
    SUBENTRY_DIMMER,
    SUBENTRY_GROUP,
    SUBENTRY_READING,
    SUBENTRY_SCENE,
    SUBENTRY_SHUTTER,
)
from .dimmers import DimmerFlow
from .entity import channels_of
from .hub import WagoConfigEntry, async_read_modules, input_key
from .readings import ReadingFlow
from .shutters import ShutterFlow
from .stored import GroupFlow, SceneFlow

_LOGGER = logging.getLogger(__name__)

CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=502): probatio.All(
            int, probatio.Range(min=1, max=65535)
        ),
    }
)


class WagoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a coupler or change its address."""

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: WagoConfigEntry) -> "WagoOptionsFlow":
        """Return the flow for the options."""
        return WagoOptionsFlow()

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: WagoConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return what can be added to a coupler."""
        return {
            SUBENTRY_READING: ReadingFlow,
            SUBENTRY_DIMMER: DimmerFlow,
            SUBENTRY_SHUTTER: ShutterFlow,
            SUBENTRY_GROUP: GroupFlow,
            SUBENTRY_SCENE: SceneFlow,
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a coupler."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match(user_input)
            if data := await self._async_connect(user_input, errors):
                return self.async_create_entry(
                    title=f"WAGO {user_input[CONF_HOST]}", data=data
                )
        return self._show("user", user_input, errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or accept changed modules."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            for other in self._async_current_entries():
                if other.entry_id != entry.entry_id and all(
                    other.data[key] == value for key, value in user_input.items()
                ):
                    return self.async_abort(reason="already_configured")
            if data := await self._async_connect(user_input, errors):
                # A loaded entry reloads itself after a change
                if entry.update_listeners:
                    return self.async_update_and_abort(entry, data=data)
                return self.async_update_reload_and_abort(entry, data=data)
        return self._show("reconfigure", user_input or dict(entry.data), errors)

    async def _async_connect(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> dict[str, Any] | None:
        """Find the modules and return the data to store."""
        try:
            modules = await async_read_modules(
                user_input[CONF_HOST], user_input[CONF_PORT]
            )
        except DiscoveryError as e:
            _LOGGER.warning("The modules are not supported: %s", e)
            errors["base"] = "unsupported_modules"
        except ModbusError:
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error while connecting")
            errors["base"] = "unknown"
        else:
            return {**user_input, CONF_MODULES: modules}
        return None

    def _show(
        self, step: str, values: dict[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        """Ask for the address."""
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(CONNECTION_SCHEMA, values),
            errors=errors,
        )


class WagoOptionsFlow(OptionsFlow):
    """Choose and adjust the inputs and allow DALI."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all options."""
        entry: WagoConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}
        if user_input is not None:
            if not set(user_input[CONF_IMMEDIATE]) <= set(user_input[CONF_BUTTONS]):
                errors[CONF_IMMEDIATE] = "no_button"
            elif user_input[CONF_AUTO_LEARN] and not user_input[CONF_PERSONS]:
                errors[CONF_PERSONS] = "no_person"
            elif user_input[CONF_FROM] >= user_input[CONF_TO]:
                errors[CONF_TO] = "too_early"
            else:
                return self.async_create_entry(data=user_input)
        inputs = [
            SelectOptionDict(
                value=input_key(module, channel),
                label=f"{module.index} ({module.type.name}): {channel.config.index}",
            )
            for module, channel in channels_of(entry.runtime_data, DigitalInput)
        ]
        choice = SelectSelector(
            SelectSelectorConfig(
                options=inputs, multiple=True, mode=SelectSelectorMode.DROPDOWN
            )
        )
        schema = probatio.Schema(
            {
                probatio.Required(CONF_BUTTONS, default=[]): choice,
                probatio.Required(CONF_IMMEDIATE, default=[]): choice,
                probatio.Required(CONF_INVERTED, default=[]): choice,
                probatio.Required(CONF_DALI, default=False): BooleanSelector(),
                probatio.Required(CONF_AUTO_LEARN, default=False): BooleanSelector(),
                probatio.Required(CONF_PERSONS, default=[]): EntitySelector(
                    EntitySelectorConfig(domain="person", multiple=True)
                ),
                probatio.Required(CONF_FROM, default="10:00:00"): TimeSelector(),
                probatio.Required(CONF_TO, default="15:00:00"): TimeSelector(),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or entry.options
            ),
            errors=errors,
        )
