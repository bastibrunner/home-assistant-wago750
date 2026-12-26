"""Groups and scenes created in Home Assistant.

What belongs to them is stored in the lamps. The subentry only holds the name and the number.
"""

import asyncio
from collections.abc import Generator, Iterable
import contextlib
import logging
from typing import Any, override

import probatio
from wg750xxx.core import DaliError, DaliModule, Hub, ModbusError, Module
from wg750xxx.core.dali import Group, Scene

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
)

from .const import CONF_DALI, DOMAIN, SUBENTRY_GROUP, SUBENTRY_SCENE
from .entity import dali_modules, device_identifiers
from .hub import WagoConfigEntry

_LOGGER = logging.getLogger(__name__)

CONF_LAMPS = "lamps"
CONF_MODULE = "module"
CONF_NUMBER = "number"
CONF_UPDATE = "update"

# Seconds the dialog waits for the scenes to be read after a start
SCENES_TIMEOUT = 20


def find_subentry(
    entry: WagoConfigEntry, module: Module, item: Group | Scene
) -> ConfigSubentry | None:
    """Return the subentry of a group or a scene, None if it was not created here."""
    kind = SUBENTRY_GROUP if isinstance(item, Group) else SUBENTRY_SCENE
    data = {CONF_MODULE: module.index, CONF_NUMBER: item.number}
    for subentry in entry.subentries.values():
        if subentry.subentry_type == kind and subentry.data == data:
            return subentry
    return None


def find_item(hub: Hub, subentry: ConfigSubentry) -> Group | Scene | None:
    """Return the group or the scene of a subentry, None if the module is gone."""
    if subentry.subentry_type not in (SUBENTRY_GROUP, SUBENTRY_SCENE):
        return None
    for module, dali in dali_modules(hub):
        if module.index == subentry.data[CONF_MODULE]:
            is_group = subentry.subentry_type == SUBENTRY_GROUP
            items: list[Any] = dali.groups if is_group else dali.scenes
            return items[subentry.data[CONF_NUMBER]]
    return None


def lamps_of(item: Group | Scene) -> list[int]:
    """Return the numbers of the lamps."""
    return item.members if isinstance(item, Group) else list(item.levels)


async def async_clear(hub: Hub, subentry: ConfigSubentry) -> None:
    """Remove a deleted group or scene from the lamps, so that its number is free again."""
    item = find_item(hub, subentry)
    try:
        if isinstance(item, Group):
            await item.set_members([])
        elif item is not None:
            await item.clear()
    except (DaliError, ModbusError, RuntimeError) as e:
        _LOGGER.warning(
            "%s was deleted, but is still stored in some lamps: %s", subentry.title, e
        )


def check_subentries(
    hass: HomeAssistant, entry: WagoConfigEntry, kind: str, dali: DaliModule
) -> None:
    """Tell the user about groups or scenes the lamps do not know any more."""
    if not all(lamp.available for lamp in dali.lamps.values()):
        return  # the missing lamps may know them
    for subentry in entry.subentries.values():
        item = find_item(entry.runtime_data, subentry)
        items: Iterable[Group | Scene] = (*dali.groups, *dali.scenes)
        if subentry.subentry_type != kind or item is None or item not in items:
            continue
        issue_id = f"not_stored_{subentry.subentry_id}"
        if lamps_of(item):
            ir.async_delete_issue(hass, DOMAIN, issue_id)
        else:
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="not_stored",
                translation_placeholders={"name": subentry.title},
            )


class DaliSubentryFlow[T: (Group, Scene)](ConfigSubentryFlow):
    """Add or change a group or a scene."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add one."""
        return await self._async_edit("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change one."""
        return await self._async_edit("reconfigure", user_input)

    def _free(self, dali: DaliModule) -> list[T]:
        """Return what is not used in the lamps."""
        raise NotImplementedError

    async def _async_store(
        self, item: T, lamps: list[int], user_input: dict[str, Any]
    ) -> None:
        """Write to the lamps."""
        raise NotImplementedError

    async def _async_prepare(self, dali: DaliModule) -> None:
        """Wait until the lamps are known well enough."""

    def _fields(self) -> dict[Any, Any]:
        """Return additional fields."""
        return {}

    async def _async_edit(
        self, step: str, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Ask for the name and the lamps and store them."""
        entry: WagoConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        if not entry.options.get(CONF_DALI, False):
            return self.async_abort(reason="dali_off")
        hub = entry.runtime_data
        subentry = None
        values = user_input
        if self.source == SOURCE_RECONFIGURE:
            subentry = self._get_reconfigure_subentry()
            item = find_item(hub, subentry)
            if item is None:
                return self.async_abort(reason="module_missing")
            if values is None:
                index = subentry.data[CONF_MODULE]
                lamps = [f"{index}:{number}" for number in lamps_of(item)]
                values = {CONF_NAME: subentry.title, CONF_LAMPS: lamps}

        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            try:
                data = await self._async_save(entry, subentry, user_input, errors)
            except (DaliError, ModbusError, RuntimeError) as e:
                errors["base"] = "not_stored"
                placeholders["error"] = str(e)
            else:
                if data is not None and subentry is not None:
                    return self.async_update_and_abort(
                        entry, subentry, title=user_input[CONF_NAME]
                    )
                if data is not None:
                    return self.async_create_entry(
                        title=user_input[CONF_NAME], data=data
                    )

        schema = probatio.Schema(
            {
                probatio.Required(CONF_NAME): TextSelector(),
                probatio.Required(CONF_LAMPS): SelectSelector(
                    SelectSelectorConfig(options=self._lamp_options(), multiple=True)
                ),
                **self._fields(),
            }
        )
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(schema, values),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _async_save(
        self,
        entry: WagoConfigEntry,
        subentry: ConfigSubentry | None,
        user_input: dict[str, Any],
        errors: dict[str, str],
    ) -> dict[str, Any] | None:
        """Write to the lamps and return the data of the subentry, or None with an error."""
        user_input[CONF_NAME] = user_input[CONF_NAME].strip()
        if not user_input[CONF_NAME]:
            errors[CONF_NAME] = "no_name"
            return None
        selected = [tuple(map(int, key.split(":"))) for key in user_input[CONF_LAMPS]]
        indexes = {index for index, _ in selected}
        if not selected:
            errors[CONF_LAMPS] = "no_lamps"
            return None
        if len(indexes) > 1 or (subentry and indexes != {subentry.data[CONF_MODULE]}):
            errors[CONF_LAMPS] = "one_module"
            return None
        module, dali = next(
            (module, dali)
            for module, dali in dali_modules(entry.runtime_data)
            if module.index in indexes
        )
        lamps = [number for _, number in selected]
        try:
            await self._async_prepare(dali)
        except TimeoutError:
            errors["base"] = "still_reading"
            return None

        item: Any
        if subentry is not None:
            item = find_item(entry.runtime_data, subentry)
            await self._async_store(item, lamps, user_input)
            return dict(subentry.data)
        # A number may be free in the lamps, but still belong to a subentry
        free = [i for i in self._free(dali) if find_subentry(entry, module, i) is None]
        if not free:
            errors["base"] = "none_free"
            return None
        item = free[0]
        data = {CONF_MODULE: module.index, CONF_NUMBER: item.number}
        try:
            await self._async_store(item, lamps, user_input)
        except DaliError, ModbusError, RuntimeError:
            # Otherwise a half of it would use up the number
            with contextlib.suppress(DaliError, ModbusError, RuntimeError):
                await (
                    item.set_members([]) if isinstance(item, Group) else item.clear()
                )
            raise
        return data

    def _lamp_options(self) -> list[SelectOptionDict]:
        """Return all lamps with the names given by the user."""
        entry: WagoConfigEntry = self._get_entry()
        return list(_lamp_options(self.hass, entry))


def _lamp_options(
    hass: HomeAssistant, entry: WagoConfigEntry
) -> Generator[SelectOptionDict]:
    """Return all lamps with the names given by the user and their number."""
    devices = {
        identifier: device
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        for identifier in device.identifiers
    }
    for module, dali in dali_modules(entry.runtime_data):
        for lamp in dali.lamps.values():
            device = devices[next(iter(device_identifiers(entry, lamp)))]
            label = device.name or str(lamp.number)
            if device.name_by_user:
                label = f"{device.name_by_user} ({lamp.number})"
            yield SelectOptionDict(value=f"{module.index}:{lamp.number}", label=label)


class GroupFlow(DaliSubentryFlow[Group]):
    """Add or change a group."""

    @override
    def _free(self, dali: DaliModule) -> list[Group]:
        return [dali.groups[number] for number in dali.free_groups]

    @override
    async def _async_store(
        self, item: Group, lamps: list[int], user_input: dict[str, Any]
    ) -> None:
        await item.set_members(lamps)


class SceneFlow(DaliSubentryFlow[Scene]):
    """Add or change a scene; the present brightness is stored."""

    @override
    def _free(self, dali: DaliModule) -> list[Scene]:
        return [dali.scenes[number] for number in dali.free_scenes]

    @override
    async def _async_prepare(self, dali: DaliModule) -> None:
        async with asyncio.timeout(SCENES_TIMEOUT):
            await dali.wait_for_scenes()

    @override
    def _fields(self) -> dict[Any, Any]:
        if self.source != SOURCE_RECONFIGURE:
            return {}
        return {probatio.Required(CONF_UPDATE, default=False): BooleanSelector()}

    @override
    async def _async_store(
        self, item: Scene, lamps: list[int], user_input: dict[str, Any]
    ) -> None:
        stored = item.levels
        if user_input.get(CONF_UPDATE, True) or not stored.keys() & set(lamps):
            await item.store_current(lamps)
            return
        # Keep the brightness of the scene and use the present one for new lamps only
        dali = next(
            dali
            for _, dali in dali_modules(self._get_entry().runtime_data)
            if item in dali.scenes
        )
        levels = {}
        for number in lamps:
            level = stored.get(number, dali.lamps[number].level)
            if level is None:
                raise DaliError(f"The brightness of lamp {number} is not known")
            levels[number] = level
        await item.store(levels)
