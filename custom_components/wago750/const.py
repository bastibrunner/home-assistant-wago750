"""Constants of the WAGO 750 integration."""

from typing import Final

DOMAIN: Final = "wago750"

CONF_BUTTONS: Final = "buttons"
CONF_CHANNEL: Final = "channel"
CONF_DALI: Final = "dali"
CONF_IMMEDIATE: Final = "immediate"
CONF_INVERTED: Final = "inverted"
CONF_MODULES: Final = "modules"

SUBENTRY_DIMMER: Final = "dimmer"
SUBENTRY_GROUP: Final = "group"
SUBENTRY_READING: Final = "reading"
SUBENTRY_SCENE: Final = "scene"

# Milliseconds; buttons need 100 ms or less
UPDATE_INTERVAL: Final = 100
