"""Actions for shutters and for the setup and the diagnosis of DALI lamps.

Actions for lamps use a light entity, those for the numbers of the lamps the DALI module.
"""

from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any

import probatio
from wg750xxx.core import DaliModule, Lamp, Module
from wg750xxx.core.dali import Group

from homeassistant.components.cover import ATTR_POSITION, DOMAIN as COVER_DOMAIN
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.service import (
    async_register_admin_service,
    async_register_platform_entity_service,
)

from .const import CONF_DALI, DOMAIN
from .cover import ShutterEntity
from .entity import command_errors, dali_modules, device_identifiers
from .hub import WagoConfigEntry
from .light import DaliLight

ATTR_BUS_FAILURE = "bus_failure_brightness"
ATTR_BUS_FAILURE_KEEP = "bus_failure_keep_brightness"
ATTR_CONFIRM = "confirm"
ATTR_FADE_RATE = "fade_rate"
ATTR_FADE_TIME = "fade_time"
ATTR_IGNORE_CONTACT = "ignore_contact"
ATTR_LIGHT_UP = "light_up"
ATTR_MAXIMUM = "max_brightness"
ATTR_MINIMUM = "min_brightness"
ATTR_NEW_NUMBER = "new_number"
ATTR_NUMBER = "number"
ATTR_POWER_ON = "power_on_brightness"
ATTR_POWER_ON_LAST = "power_on_last_brightness"
ATTR_TIMES = "times"

MAX_LEVEL = 254

NUMBER = probatio.All(probatio.Coerce(int), probatio.Range(min=0, max=63))
PERCENT = probatio.All(probatio.Coerce(float), probatio.Range(min=0, max=100))
CONFIRM = {probatio.Required(ATTR_CONFIRM): cv.boolean}
LIGHT_UP = {probatio.Optional(ATTR_LIGHT_UP, default=True): cv.boolean}

type ModuleAction = Callable[
    [WagoConfigEntry, Module, DaliModule, ServiceCall], Awaitable[ServiceResponse]
]


def _error(key: str, **placeholders: str) -> ServiceValidationError:
    """Create an error for a wrong input."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )


def _check_confirmation(call: ServiceCall) -> None:
    """Refuse what may lose settings, unless the user has confirmed it."""
    if not call.data[ATTR_CONFIRM]:
        raise _error("not_confirmed")


def _to_level(percent: float) -> int:
    """Convert percent to the brightness of a lamp; only 0 is off."""
    return max(1, round(percent * MAX_LEVEL / 100)) if percent else 0


def _to_percent(level: int | None) -> float | None:
    """Convert the brightness of a lamp to percent."""
    return None if level is None else round(level * 100 / MAX_LEVEL, 1)


def _lamp(entity: Entity) -> Lamp:
    """Return the lamp of a light."""
    if isinstance(entity, DaliLight) and isinstance(entity.light, Lamp):
        return entity.light
    raise _error("no_lamp", entity=entity.entity_id)


async def _move_shutter(entity: Entity, call: ServiceCall) -> None:
    """Drive a shutter, if wanted in spite of its open contact."""
    if not isinstance(entity, ShutterEntity):
        raise _error("no_shutter", entity=entity.entity_id)
    await entity.async_move(
        call.data[ATTR_POSITION], ignore_contact=call.data[ATTR_IGNORE_CONTACT]
    )


async def _blink(entity: Entity, call: ServiceCall) -> None:
    """Have a lamp or a group blink."""
    if not isinstance(entity, DaliLight):
        raise _error("no_lamp", entity=entity.entity_id)
    light: Lamp | Group = entity.light
    with command_errors():
        await light.blink(call.data[ATTR_TIMES])


async def _get_lamp_info(entity: Entity, _: ServiceCall) -> ServiceResponse:
    """Read everything a lamp tells about itself."""
    setup = _lamp(entity).setup
    with command_errors():
        settings = await setup.query_settings()
        status = await setup.query_status()
        info = await setup.query_info()
    version = info.version
    return {
        ATTR_MINIMUM: _to_percent(settings.min_level),
        ATTR_MAXIMUM: _to_percent(settings.max_level),
        "lowest_possible_brightness": _to_percent(settings.physical_min_level),
        # None is the last brightness, or no change
        ATTR_POWER_ON: _to_percent(settings.power_on_level),
        ATTR_BUS_FAILURE: _to_percent(settings.system_failure_level),
        ATTR_FADE_TIME: round(settings.fade_time, 1),
        ATTR_FADE_RATE: round(settings.fade_rate, 1),
        "status": asdict(status),
        # From version 2 on, the lower two bits are the minor version
        "dali_version": f"{version >> 2}.{version & 3}"
        if version > 3
        else str(version),
        "device_type": info.device_type,
        "long_address": f"{info.long_address:06X}",
    }


async def _set_lamp_settings(entity: Entity, call: ServiceCall) -> None:
    """Store the settings given in a lamp."""
    lamp, data = _lamp(entity), call.data
    with command_errors():
        if ATTR_MINIMUM in data or ATTR_MAXIMUM in data:
            await _set_limits(lamp, data.get(ATTR_MINIMUM), data.get(ATTR_MAXIMUM))
        if ATTR_POWER_ON_LAST in data:
            await lamp.setup.set_power_on_level(None)
        elif ATTR_POWER_ON in data:
            await lamp.setup.set_power_on_level(_to_level(data[ATTR_POWER_ON]))
        if ATTR_BUS_FAILURE_KEEP in data:
            await lamp.setup.set_system_failure_level(None)
        elif ATTR_BUS_FAILURE in data:
            await lamp.setup.set_system_failure_level(_to_level(data[ATTR_BUS_FAILURE]))
        if ATTR_FADE_TIME in data:
            await lamp.setup.set_fade_time(data[ATTR_FADE_TIME])
        if ATTR_FADE_RATE in data:
            await lamp.setup.set_fade_rate(data[ATTR_FADE_RATE])


async def _set_limits(lamp: Lamp, minimum: float | None, maximum: float | None) -> None:
    """Set the lowest and the highest brightness in an order the lamp accepts."""
    old = await lamp.setup.query_settings()
    low = old.min_level if minimum is None else _to_level(minimum)
    high = old.max_level if maximum is None else _to_level(maximum)
    if not old.physical_min_level <= low <= high:
        raise _error("wrong_limits", lowest=str(_to_percent(old.physical_min_level)))
    if high >= old.min_level:
        await lamp.setup.set_max_level(high)
        await lamp.setup.set_min_level(low)
    else:
        await lamp.setup.set_min_level(low)
        await lamp.setup.set_max_level(high)


async def _reset_lamp(entity: Entity, call: ServiceCall) -> None:
    """Delete all settings, groups and scenes of a lamp."""
    _check_confirmation(call)
    lamp = _lamp(entity)
    entry = entity.platform.config_entry
    assert entry is not None
    try:
        with command_errors():
            await lamp.setup.reset(confirm=True)
    finally:
        # Groups and scenes may have lost their last lamp
        entity.hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_find_lamps(
    hass: HomeAssistant, entry: WagoConfigEntry, dali: DaliModule
) -> list[int]:
    """Look for lamps with a number that were not known yet."""
    with command_errors():
        found = await dali.setup.find_lamps()
    if found:
        hass.config_entries.async_schedule_reload(entry.entry_id)
    return found


async def async_assign_new_lamps(
    hass: HomeAssistant, entry: WagoConfigEntry, dali: DaliModule, *, light_up: bool
) -> list[int]:
    """Give numbers to all lamps without one."""
    try:
        with command_errors():
            return await dali.setup.assign_new_lamps(light_up=light_up)
    finally:
        # Even after an error some lamps may be new
        hass.config_entries.async_schedule_reload(entry.entry_id)


async def _find_lamps(
    entry: WagoConfigEntry, _: Module, dali: DaliModule, call: ServiceCall
) -> ServiceResponse:
    """Look for lamps."""
    return {"new_lamps": list(await async_find_lamps(call.hass, entry, dali))}


async def _assign_new_lamps(
    entry: WagoConfigEntry, _: Module, dali: DaliModule, call: ServiceCall
) -> ServiceResponse:
    """Give numbers to new lamps."""
    new = await async_assign_new_lamps(
        call.hass, entry, dali, light_up=call.data[ATTR_LIGHT_UP]
    )
    return {"new_lamps": list(new)}


async def _change_all(
    entry: WagoConfigEntry, call: ServiceCall, change: Awaitable[list[int] | None]
) -> ServiceResponse:
    """Change numbers and create the entities again."""
    try:
        with command_errors():
            lamps = await change
    finally:
        call.hass.config_entries.async_schedule_reload(entry.entry_id)
    return {"lamps": list(lamps or [])}


async def _separate_lamps(
    entry: WagoConfigEntry, _: Module, dali: DaliModule, call: ServiceCall
) -> ServiceResponse:
    """Give new numbers to lamps that share one."""
    _check_confirmation(call)
    number = _known_lamp(dali, call.data[ATTR_NUMBER])
    change = dali.setup.separate_lamps(
        number, confirm=True, light_up=call.data[ATTR_LIGHT_UP]
    )
    return await _change_all(entry, call, change)


async def _reassign_all_lamps(
    entry: WagoConfigEntry, _: Module, dali: DaliModule, call: ServiceCall
) -> ServiceResponse:
    """Give new numbers to all lamps."""
    _check_confirmation(call)
    change = dali.setup.reassign_all_lamps(
        confirm=True, light_up=call.data[ATTR_LIGHT_UP]
    )
    return await _change_all(entry, call, change)


async def _delete_number(
    entry: WagoConfigEntry, _: Module, dali: DaliModule, call: ServiceCall
) -> ServiceResponse:
    """Take away the number of a lamp."""
    _check_confirmation(call)
    number = _known_lamp(dali, call.data[ATTR_NUMBER])
    await _change_all(entry, call, dali.setup.delete_number(number, confirm=True))
    return None


async def _delete_all_numbers(
    entry: WagoConfigEntry, _: Module, dali: DaliModule, call: ServiceCall
) -> ServiceResponse:
    """Take away the numbers of all lamps."""
    _check_confirmation(call)
    await _change_all(entry, call, dali.setup.delete_all_numbers(confirm=True))
    return None


async def _change_number(
    entry: WagoConfigEntry, module: Module, dali: DaliModule, call: ServiceCall
) -> ServiceResponse:
    """Give a lamp another number; its device with name, room and entities moves along."""
    hass = call.hass
    old, new = _known_lamp(dali, call.data[ATTR_NUMBER]), call.data[ATTR_NEW_NUMBER]
    prefix = f"{entry.entry_id}_{module.id}_"
    old_id, new_id = (f"{prefix}{number}_dali" for number in (old, new))
    devices = dr.async_get(hass)
    if devices.async_get_device_by_identifier((DOMAIN, new_id), entry.entry_id):
        raise _error("number_in_use", number=str(new))
    with command_errors():
        try:
            await dali.setup.change_number(old, new)
        except ValueError as e:  # an unknown lamp in the meantime
            raise _error("number_in_use", number=str(new)) from e
    # The entities must not exist while they get another id
    if not await hass.config_entries.async_unload(entry.entry_id):
        raise HomeAssistantError("The integration could not be stopped")
    try:
        if device := devices.async_get_device_by_identifier(
            (DOMAIN, old_id), entry.entry_id
        ):
            devices.async_update_device(device.id, new_identifiers={(DOMAIN, new_id)})
        entities = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
            if entity.unique_id == old_id or entity.unique_id.startswith(f"{old_id}_"):
                entities.async_update_entity(
                    entity.entity_id,
                    new_unique_id=new_id + entity.unique_id.removeprefix(old_id),
                )
    finally:
        await hass.config_entries.async_setup(entry.entry_id)
    return None


def _known_lamp(dali: DaliModule, number: int) -> int:
    """Return the number if there is such a lamp."""
    if number not in dali.lamps:
        raise _error("unknown_lamp", number=str(number))
    return number


def _find_module(
    hass: HomeAssistant, device_id: str
) -> tuple[WagoConfigEntry, Module, DaliModule]:
    """Return the DALI module of a device."""
    device = dr.async_get(hass).async_get(device_id)
    entries: list[WagoConfigEntry] = hass.config_entries.async_entries(DOMAIN)
    for entry in entries:
        if device is None or entry.entry_id != device.config_entry_id:
            continue
        if entry.state is not ConfigEntryState.LOADED:
            raise _error("not_loaded")
        for module, dali in dali_modules(entry.runtime_data):
            if device_identifiers(entry, module) & device.identifiers:
                if not entry.options.get(CONF_DALI, False):
                    raise _error("dali_off")
                return entry, module, dali
    raise _error("no_dali_module")


@callback
def async_register_actions(hass: HomeAssistant) -> None:
    """Register all actions."""
    settings = {
        probatio.Optional(ATTR_MINIMUM): PERCENT,
        probatio.Optional(ATTR_MAXIMUM): PERCENT,
        probatio.Exclusive(ATTR_POWER_ON, "power_on"): PERCENT,
        probatio.Exclusive(ATTR_POWER_ON_LAST, "power_on"): True,
        probatio.Exclusive(ATTR_BUS_FAILURE, "bus_failure"): PERCENT,
        probatio.Exclusive(ATTR_BUS_FAILURE_KEEP, "bus_failure"): True,
        probatio.Optional(ATTR_FADE_TIME): probatio.All(
            probatio.Coerce(float), probatio.Range(min=0, max=90.5)
        ),
        probatio.Optional(ATTR_FADE_RATE): probatio.All(
            probatio.Coerce(float), probatio.Range(min=2.8, max=358)
        ),
    }
    times = probatio.All(probatio.Coerce(int), probatio.Range(min=1, max=60))
    lamp_actions: list[tuple[str, Any, Any, bool, SupportsResponse]] = [
        (
            "blink",
            _blink,
            {probatio.Optional(ATTR_TIMES, default=5): times},
            False,
            SupportsResponse.NONE,
        ),
        ("get_lamp_info", _get_lamp_info, None, False, SupportsResponse.ONLY),
        (
            "set_lamp_settings",
            _set_lamp_settings,
            settings,
            True,
            SupportsResponse.NONE,
        ),
        ("reset_lamp", _reset_lamp, CONFIRM, True, SupportsResponse.NONE),
    ]
    for name, func, schema, admin_only, response in lamp_actions:
        async_register_platform_entity_service(
            hass,
            DOMAIN,
            name,
            admin_only=admin_only,
            entity_domain=LIGHT_DOMAIN,
            func=func,
            schema=schema,
            supports_response=response,
        )

    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "move_shutter",
        entity_domain=COVER_DOMAIN,
        func=_move_shutter,
        schema={
            probatio.Required(ATTR_POSITION): probatio.All(
                probatio.Coerce(int), probatio.Range(min=0, max=100)
            ),
            probatio.Optional(ATTR_IGNORE_CONTACT, default=False): cv.boolean,
        },
    )

    number = {probatio.Required(ATTR_NUMBER): NUMBER}
    module_actions: list[tuple[str, ModuleAction, dict[Any, Any], SupportsResponse]] = [
        ("find_lamps", _find_lamps, {}, SupportsResponse.OPTIONAL),
        ("assign_new_lamps", _assign_new_lamps, LIGHT_UP, SupportsResponse.OPTIONAL),
        (
            "separate_lamps",
            _separate_lamps,
            number | LIGHT_UP | CONFIRM,
            SupportsResponse.OPTIONAL,
        ),
        (
            "reassign_all_lamps",
            _reassign_all_lamps,
            LIGHT_UP | CONFIRM,
            SupportsResponse.OPTIONAL,
        ),
        (
            "change_number",
            _change_number,
            number | {probatio.Required(ATTR_NEW_NUMBER): NUMBER},
            SupportsResponse.NONE,
        ),
        ("delete_number", _delete_number, number | CONFIRM, SupportsResponse.NONE),
        ("delete_all_numbers", _delete_all_numbers, CONFIRM, SupportsResponse.NONE),
    ]
    for name, action, fields, response in module_actions:
        _register_module_action(hass, name, action, fields, response)


def _register_module_action(
    hass: HomeAssistant,
    name: str,
    action: ModuleAction,
    fields: dict[Any, Any],
    response: SupportsResponse,
) -> None:
    """Register an action for a DALI module, which only administrators may use."""

    async def run(call: ServiceCall) -> ServiceResponse:
        entry, module, dali = _find_module(hass, call.data[ATTR_DEVICE_ID])
        result = await action(entry, module, dali, call)
        return result if call.return_response else None

    async_register_admin_service(
        hass,
        DOMAIN,
        name,
        run,
        probatio.Schema({probatio.Required(ATTR_DEVICE_ID): cv.string, **fields}),
        response,
    )
