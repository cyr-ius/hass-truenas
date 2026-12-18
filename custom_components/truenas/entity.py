"""Truenas entity model."""

import inspect
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT, CONF_SSL
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TruenasDataUpdateCoordinator
from .helpers import finditem

# `via_device` was deprecated in favor of `via_device_id` (HA 2026.9), but
# older HA versions do not accept `via_device_id` as a kwarg, so detect
# support at runtime instead of hard-depending on a minimum HA version.
_SUPPORTS_VIA_DEVICE_ID = (
    "via_device_id"
    in inspect.signature(dr.DeviceRegistry.async_get_or_create).parameters
)

# `async_get_device` is deprecated in favor of `async_get_device_by_identifier`
# (HA 2026.9), but older HA versions do not have that method, so detect
# support at runtime instead of hard-depending on a minimum HA version.
_SUPPORTS_DEVICE_BY_IDENTIFIER = hasattr(
    dr.DeviceRegistry, "async_get_device_by_identifier"
)


def _configuration_url(data: Mapping[str, Any]) -> str:
    """Return the TrueNAS web UI URL, using TLS when the integration does."""
    scheme, default_port = ("https", 443) if data.get(CONF_SSL, True) else ("http", 80)
    host: str = data[CONF_HOST]
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # IPv6 literal
    port = data.get(CONF_PORT)
    netloc = host if port in (None, default_port) else f"{host}:{port}"
    return f"{scheme}://{netloc}"


@dataclass(frozen=True, kw_only=True)
class TruenasEntityDescription:
    """Base class for entity description."""

    api: str
    attribute: str
    name: str
    key: str
    device: str
    id: str | None = None
    extra_attributes: list[str] | None = None


class TruenasEntity(CoordinatorEntity[TruenasDataUpdateCoordinator], Entity):
    """Define entity."""

    _attr_has_entity_name = True
    entity_description: TruenasEntityDescription

    def __init__(
        self,
        coordinator: TruenasDataUpdateCoordinator,
        entity_description: TruenasEntityDescription,
        uid: str | int | None = None,
    ) -> None:
        """Initialize."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self.uid = uid

        if isinstance(entity_description.name, str) and entity_description.name:
            self._attr_name = entity_description.name.capitalize()
        if uid:
            # TrueNAS ids can be integers (e.g. cloud sync tasks): only the
            # name is a string, self.uid keeps the API type for data lookups.
            self._attr_name = (
                f"{uid} {self.name}".capitalize()
                if isinstance(self.name, str)
                else str(uid).capitalize()
            )

        # Device info
        system_info = coordinator.data.get("system_infos", {})
        device_name = coordinator.config_entry.data[CONF_NAME].capitalize()
        identifier = f"{device_name} {entity_description.device}"
        via_device_info: dict[str, Any]
        if _SUPPORTS_VIA_DEVICE_ID:
            device_registry = dr.async_get(coordinator.hass)
            if _SUPPORTS_DEVICE_BY_IDENTIFIER:
                system_device = device_registry.async_get_device_by_identifier(
                    (DOMAIN, system_info["hostname"]),
                    coordinator.config_entry.entry_id,
                )
            else:
                system_device = device_registry.async_get_device(
                    identifiers={(DOMAIN, system_info["hostname"])}
                )
            via_device_info = {
                "via_device_id": system_device.id if system_device else None
            }
        else:
            via_device_info = {"via_device": (DOMAIN, system_info["hostname"])}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, identifier)},
            manufacturer=system_info.get("system_manufacturer"),
            model=system_info.get("system_product"),
            name=identifier,
            **via_device_info,
        )
        if entity_description.device == "System":
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, system_info["hostname"])},
                manufacturer=system_info.get("system_manufacturer"),
                sw_version=system_info.get("version"),
                model=system_info.get("system_product"),
                configuration_url=_configuration_url(coordinator.config_entry.data),
                name=identifier,
            )

        # Unique id
        self._attr_unique_id = (
            f"{device_name}-{entity_description.key}-{self.uid}"
            if uid
            else f"{device_name}-{entity_description.key}"
        )

        # Data for device
        self.device_data = self._handle_data_finder()

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the state attributes."""
        if self.entity_description.extra_attributes:
            return {
                key: finditem(self.device_data, key)
                for key in self.entity_description.extra_attributes
            }
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.device_data = self._handle_data_finder()
        super()._handle_coordinator_update()

    @callback
    def _handle_data_finder(self, default: Any | None = None) -> Any:
        """Find data."""
        data = finditem(self.coordinator.data, self.entity_description.api, default)
        if self.uid and isinstance(data, list):
            data = next(
                (d for d in data if d.get(self.entity_description.id) == self.uid),
                default,
            )
        return data
