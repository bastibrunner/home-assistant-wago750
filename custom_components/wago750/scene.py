"""DALI scenes."""

from typing import Any, override

from wg750xxx.core import DaliModule, Module
from wg750xxx.core.dali import Scene as DaliScene

from homeassistant.components.scene import Scene
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_DALI, SUBENTRY_SCENE
from .entity import WagoEntity, command_errors, dali_modules, device_link
from .hub import WagoConfigEntry
from .stored import check_subentries, find_subentry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WagoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the entities later, as reading the scenes of all lamps takes a while."""
    if not entry.options.get(CONF_DALI, False):
        return

    async def add_scenes(module: Module, dali: DaliModule) -> None:
        try:
            await dali.wait_for_scenes()
        except RuntimeError:
            return  # stopped in the meantime
        check_subentries(hass, entry, SUBENTRY_SCENE, dali)
        for scene in dali.scenes:
            if scene.levels:
                subentry = find_subentry(entry, module, scene)
                async_add_entities(
                    [SceneEntity(entry, module, scene, subentry)],
                    config_subentry_id=subentry.subentry_id if subentry else None,
                )

    for module, dali in dali_modules(entry.runtime_data):
        entry.async_create_background_task(
            hass, add_scenes(module, dali), f"wago750 scenes {module.id}"
        )


class SceneEntity(WagoEntity, Scene):
    """A scene stored in the lamps; one command switches all of them."""

    _attr_translation_key = "scene"

    def __init__(
        self,
        entry: WagoConfigEntry,
        module: Module,
        scene: DaliScene,
        subentry: ConfigSubentry | None,
    ) -> None:
        """Create the entity, with its own device if it was created in Home Assistant."""
        self._scene = scene
        if subentry is not None:
            super().__init__(entry, subentry.subentry_id)
            self._attr_name = None
            self._attr_device_info = device_link(entry, subentry)
            return
        super().__init__(entry, f"{module.id}_scene_{scene.number}")
        self._attr_device_info = device_link(entry, module)
        self._attr_translation_placeholders = {"number": str(scene.number)}

    @override
    async def async_activate(self, **kwargs: Any) -> None:
        """Switch all lamps of the scene."""
        with command_errors():
            await self._scene.recall()
