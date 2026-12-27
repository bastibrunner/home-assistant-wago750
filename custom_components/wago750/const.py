"""Constants of the WAGO 750 integration."""

from typing import Final

DOMAIN: Final = "wago750"

CONF_AUTO_LEARN: Final = "auto_learn"
CONF_BUTTONS: Final = "buttons"
CONF_CHANNEL: Final = "channel"
CONF_DALI: Final = "dali"
CONF_FROM: Final = "learn_from"
CONF_IMMEDIATE: Final = "immediate"
CONF_INVERTED: Final = "inverted"
CONF_MODULES: Final = "modules"
CONF_PERSONS: Final = "persons"
CONF_TO: Final = "learn_to"
CONF_TYPES: Final = "types"

SUBENTRY_DIMMER: Final = "dimmer"
SUBENTRY_GROUP: Final = "group"
SUBENTRY_READING: Final = "reading"
SUBENTRY_SCENE: Final = "scene"
SUBENTRY_SHUTTER: Final = "shutter"

# Milliseconds; buttons need 100 ms or less
UPDATE_INTERVAL: Final = 100
