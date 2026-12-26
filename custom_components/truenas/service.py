"""Service for TrueNAS integration."""

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ENTITY_ID, CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .coordinator import TruenasDataUpdateCoordinator

SERVICE_CLOUDSYNC_RUN = "cloudsync_run"
SERVICE_DATASET_SNAPSHOT = "dataset_snapshot"
SERVICE_SERVICE_RELOAD = "service_reload"

SERVICE_SCHEMA = vol.Schema({vol.Required(CONF_ENTITY_ID): cv.entity_id})


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register services, once for all config entries."""

    async def _resolve(
        call: ServiceCall, key: str
    ) -> tuple[TruenasDataUpdateCoordinator, str]:
        """Return the coordinator owning the entity and its TrueNAS uid.

        The coordinator is looked up from the entity's own config entry, so a
        call always reaches the NAS the entity belongs to. Calls without a user
        (automations) are allowed, like for Home Assistant entity services.
        """
        entity_id: str = call.data[CONF_ENTITY_ID]
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(
                    context=call.context,
                    entity_id=entity_id,
                    permission=POLICY_CONTROL,
                )
            if not user.permissions.check_entity(entity_id, POLICY_CONTROL):
                raise Unauthorized(
                    context=call.context,
                    entity_id=entity_id,
                    permission=POLICY_CONTROL,
                )

        entry = er.async_get(hass).async_get(entity_id)
        if entry is None or entry.platform != DOMAIN or not entry.config_entry_id:
            raise ServiceValidationError(f"{entity_id} is not a TrueNAS entity")

        config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
        if config_entry is None or config_entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError(
                f"The TrueNAS entry of {entity_id} is not loaded"
            )

        prefix = f"{config_entry.data[CONF_NAME].capitalize()}-{key}-"
        uid = entry.unique_id.removeprefix(prefix)
        if not entry.unique_id.startswith(prefix) or not uid:
            raise ServiceValidationError(f"{entity_id} is not a TrueNAS {key} entity")

        return config_entry.runtime_data, uid

    async def take_snapshot(call: ServiceCall) -> None:
        """Take a snapshot of a dataset."""
        coordinator, dataset = await _resolve(call, "snapshottask")
        await coordinator.websocket.async_call(
            method="zfs.snapshot.create",
            params=[{"dataset": dataset, "name": "manual"}],
        )

    async def start_cloudsync(call: ServiceCall) -> None:
        """Start cloudsync."""
        coordinator, uid = await _resolve(call, "cloudsync")
        if not uid.isdigit():
            raise ServiceValidationError(f"Invalid cloud sync task id: {uid}")
        await coordinator.websocket.async_call(
            method="cloudsync.sync",
            params=[int(uid)],
        )

    async def service_reload(call: ServiceCall) -> None:
        """Reload a service."""
        coordinator, service_name = await _resolve(call, "service")
        await coordinator.websocket.async_call(
            method="service.reload",
            params=[service_name],
        )

    hass.services.async_register(
        DOMAIN, SERVICE_DATASET_SNAPSHOT, take_snapshot, SERVICE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CLOUDSYNC_RUN, start_cloudsync, SERVICE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SERVICE_RELOAD, service_reload, SERVICE_SCHEMA
    )
