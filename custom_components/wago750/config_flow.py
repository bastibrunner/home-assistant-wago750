"""Setup in the user interface."""

from datetime import timedelta
import logging
from typing import Any, override

import probatio
from wg750xxx.core import DaliError, DigitalInput, DiscoveryError, ModbusError

from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    FileSelector,
    FileSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TimeSelector,
)
from homeassistant.helpers.translation import async_get_translations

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
from .transfer import (
    CHANNEL_OPTIONS,
    URL,
    TransferError,
    async_apply,
    async_export,
    async_plan,
    async_write_lamps,
    check_options,
    missing_lamps,
    parse,
)

_LOGGER = logging.getLogger(__name__)

CONF_FILE = "file"
# How long the link in the dialog can be used
LINK_LIFETIME = timedelta(minutes=30)

CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=502): probatio.All(
            int, probatio.Range(min=1, max=65535)
        ),
    }
)


def _read_upload(hass: HomeAssistant, file_id: str) -> bytes:
    """Return the content of an uploaded file, which is deleted afterwards."""
    with process_uploaded_file(hass, file_id) as path:
        return path.read_bytes()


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
    """Choose and adjust the inputs, allow DALI, and transfer everything as a file."""

    def __init__(self) -> None:
        """Start without a file."""
        self._file: dict[str, Any] = {}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show what can be done."""
        return self.async_show_menu(
            step_id="init", menu_options=["settings", "download", "upload"]
        )

    async def async_step_download(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show a link to the file; it is created when the link is opened."""
        if user_input is not None:
            return await self.async_step_init()
        entry: WagoConfigEntry = self.config_entry
        try:
            await async_export(self.hass, entry)
        except TimeoutError, RuntimeError:
            return self.async_abort(reason="still_reading")
        missing = missing_lamps(entry)
        url = async_sign_path(
            self.hass, URL.format(entry_id=entry.entry_id), LINK_LIFETIME
        )
        return self.async_show_form(
            step_id="download",
            data_schema=probatio.Schema({}),
            errors={"base": "lamps_missing"} if missing else {},
            description_placeholders={
                # Without a target the user interface would open it as one of its pages.
                # Translated texts must not contain HTML themselves.
                "link": f'<a href="{url}" target="_blank">',
                "link_end": "</a>",
                "lamps": ", ".join(map(str, missing)),
            },
            last_step=False,
        )

    async def async_step_upload(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read a file and check it."""
        entry: WagoConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}
        placeholders = {"where": "", "detail": ""}
        if user_input is not None:
            try:
                self._file = parse(
                    await self.hass.async_add_executor_job(
                        _read_upload, self.hass, user_input[CONF_FILE]
                    )
                )
                await async_plan(self.hass, entry, self._file)
            except TransferError as e:
                errors["base"] = e.key
                placeholders = e.placeholders
            except TimeoutError, RuntimeError:
                errors["base"] = "still_reading"
            else:
                return await self.async_step_confirm()
        return self.async_show_form(
            step_id="upload",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_FILE): FileSelector(
                        FileSelectorConfig(accept=".yaml,.yml")
                    )
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
            last_step=False,
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the changes and make them.

        Switching on DALI needs its own consent, as no other program may use it then.
        """
        entry: WagoConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"error": ""}
        try:
            # Compared again, because something may have changed while the dialog was open
            plan = await async_plan(self.hass, entry, self._file)
        except TransferError, TimeoutError, RuntimeError:
            return self.async_abort(reason="changed_meanwhile")
        starts_dali = plan.options.get(CONF_DALI, False) and not entry.options.get(
            CONF_DALI, False
        )
        if user_input is not None:
            if starts_dali and not user_input[CONF_DALI]:
                plan.options[CONF_DALI] = False
            try:
                await async_write_lamps(plan)
            except (DaliError, ModbusError, RuntimeError) as e:
                errors["base"] = "not_stored"
                placeholders["error"] = str(e)
            else:
                async_apply(self.hass, entry, plan)
                return self.async_create_entry(data=plan.options)
        elif not (
            plan.add
            or plan.change
            or plan.remove
            or plan.write
            or plan.channels
            or plan.moved
            or plan.changed_options
            or plan.title != entry.title
        ):
            return self.async_abort(reason="no_changes")

        texts = await async_get_translations(
            self.hass, self.hass.config.language, "options", {DOMAIN}
        )
        labels = [
            texts.get(f"component.{DOMAIN}.options.step.settings.data.{key}", key)
            for key in plan.changed_options
            if key not in CHANNEL_OPTIONS
        ]
        renamed = [plan.title] if plan.title != entry.title else []
        placeholders |= {
            key: ", ".join(names) or "–"
            for key, names in {
                "added": [subentry.title for subentry in plan.add],
                "changed": renamed + [title for _, title, _ in plan.change],
                "removed": [subentry.title for subentry in plan.remove],
                "options": labels,
                "channels": plan.channels,
                "new_areas": plan.new_areas,
                "written": [title for title, _, _ in plan.write],
            }.items()
        }
        # One line for each area
        placeholders["areas"] = (
            "".join(
                f"\n- {area or '–'}: {', '.join(names)}"
                for area, names in plan.moved.items()
            )
            or "–"
        )
        fields: dict[Any, Any] = {}
        if starts_dali:
            fields[probatio.Required(CONF_DALI, default=False)] = BooleanSelector()
        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema(fields),
            errors=errors,
            description_placeholders=placeholders,
            last_step=True,
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all options."""
        entry: WagoConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}
        if user_input is not None:
            if problem := check_options(user_input):
                errors[problem[0]] = problem[1]
            else:
                # The types of the channels are chosen at the modules
                return self.async_create_entry(data={**entry.options, **user_input})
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
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or entry.options
            ),
            errors=errors,
        )
