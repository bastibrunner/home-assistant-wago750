"""Shutters with a position."""

import logging
from typing import Any, override

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import WagoEntity, command_errors, device_link
from .hub import WagoConfigEntry
from .shutters import (
    CLOSED,
    DOWN,
    OPEN,
    UP,
    PositionUnknownError,
    Shutter,
    ShutterLockedError,
    shutters_of,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities."""
    for key, shutter in shutters_of(hass, entry).items():
        async_add_entities([ShutterEntity(entry, shutter)], config_subentry_id=key)


class ShutterEntity(WagoEntity, CoverEntity):
    """Shutter at two relays."""

    _attr_name = None
    _attr_device_class = CoverDeviceClass.SHUTTER

    def __init__(self, entry: WagoConfigEntry, shutter: Shutter) -> None:
        """Create the entity."""
        super().__init__(entry, shutter.subentry.subentry_id)
        self._shutter = shutter
        self._attr_device_info = device_link(entry, shutter.subentry)

    @property
    @override
    def supported_features(self) -> CoverEntityFeature:
        """Positions need the times of the shutter."""
        features = (
            CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        )
        if self._shutter.has_times:
            features |= CoverEntityFeature.SET_POSITION
        return features

    @property
    @override
    def current_cover_position(self) -> int | None:
        """Calculated position; only the ends themselves are 0 and 100."""
        position = self._shutter.position
        if position is None or position in (CLOSED, OPEN):
            return None if position is None else int(position)
        return min(max(round(position), CLOSED + 1), OPEN - 1)

    @property
    @override
    def is_closed(self) -> bool | None:
        """Whether the shutter is at the lower end."""
        position = self.current_cover_position
        return None if position is None else position == CLOSED

    @property
    @override
    def is_opening(self) -> bool:
        """Whether it goes up."""
        return self._shutter.direction == UP

    @property
    @override
    def is_closing(self) -> bool:
        """Whether it goes down."""
        return self._shutter.direction == DOWN

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """What the template for buttons needs."""
        return {
            "last_direction": "up" if self._shutter.last_direction == UP else "down",
            "learning": self._shutter.learning,
        }

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Go up."""
        await self.async_move(OPEN)

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Go down."""
        await self.async_move(CLOSED)

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Go to a position."""
        await self.async_move(kwargs[ATTR_POSITION])

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop."""
        with command_errors():
            await self._shutter.async_stop()

    async def async_move(self, position: int, *, ignore_contact: bool = False) -> None:
        """Go to a position unless the contact forbids it.

        A person gets an error then. Automations go on with their next step.
        """
        try:
            with command_errors():
                await self._shutter.async_move(position, ignore_contact=ignore_contact)
        except ShutterLockedError as e:
            if self._context is None or self._context.user_id is None:
                _LOGGER.info("%s does not go down: its contact is open", self.entity_id)
                return
            raise self._error("shutter_locked") from e
        except PositionUnknownError as e:
            raise self._error("position_unknown") from e

    def _error(self, key: str) -> ServiceValidationError:
        """Create an error for the user."""
        return ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"entity": self.entity_id},
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the shutter."""
        await super().async_added_to_hass()
        self.async_on_remove(self._shutter.subscribe(self._changed))
