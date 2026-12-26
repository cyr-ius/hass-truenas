"""Button for TrueNAS integration."""

import logging
from dataclasses import dataclass
from typing import Final

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from truenaspy import TruenasException

from .coordinator import TruenasConfigEntry
from .entity import TruenasEntity, TruenasEntityDescription


@dataclass(frozen=True, kw_only=True)
class TruenasButtonEntityDescription(ButtonEntityDescription, TruenasEntityDescription):
    """Class describing entities."""

    fn: str
    attribute: str | None = None


BUTTON_LIST: Final[tuple[TruenasButtonEntityDescription, ...]] = (
    TruenasButtonEntityDescription(
        key="restart",
        name="Restart",
        icon="mdi:restart-alert",
        fn="system.reboot",
        device="System",
        api="system_infos",
    ),
    TruenasButtonEntityDescription(
        key="stop",
        name="Stop",
        icon="mdi:stop",
        fn="system.shutdown",
        device="System",
        api="system_infos",
    ),
)

_LOGGER = logging.getLogger(__name__)

# TrueNAS requires a non-empty reason to reboot or shut down.
_REASON: Final = "Requested from Home Assistant"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TruenasConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensor."""
    coordinator = entry.runtime_data
    entities = [ButtonSensor(coordinator, description) for description in BUTTON_LIST]
    async_add_entities(entities)


class ButtonSensor(TruenasEntity, ButtonEntity):
    """Representation of a button for TrueNAS."""

    entity_description: TruenasButtonEntityDescription

    async def async_press(self) -> None:
        """Handle the button press."""
        try:
            await self.coordinator.websocket.async_call(
                method=self.entity_description.fn, params=[_REASON]
            )
        except TruenasException as error:
            _LOGGER.error(error)
        else:
            await self.coordinator.async_refresh()
