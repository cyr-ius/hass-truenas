"""Tests for TrueNAS services."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ENTITY_ID, CONF_NAME
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.truenas.const import DOMAIN
from custom_components.truenas.coordinator import TruenasDataUpdateCoordinator
from custom_components.truenas.service import (
    SERVICE_CLOUDSYNC_RUN,
    SERVICE_DATASET_SNAPSHOT,
    SERVICE_SERVICE_RELOAD,
)

from .const import MOCK_USER_INPUT


def _last_call_kwargs(coordinator: TruenasDataUpdateCoordinator) -> dict:
    """Return the kwargs of the last websocket async_call."""
    return coordinator.websocket.async_call.call_args.kwargs


# ---------------------------------------------------------------------------
# Service registration
# ---------------------------------------------------------------------------


async def test_services_are_registered(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """The three services are registered during setup."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, SERVICE_DATASET_SNAPSHOT)
    assert hass.services.has_service(DOMAIN, SERVICE_CLOUDSYNC_RUN)
    assert hass.services.has_service(DOMAIN, SERVICE_SERVICE_RELOAD)


# ---------------------------------------------------------------------------
# service_reload
# ---------------------------------------------------------------------------


async def test_service_reload_calls_websocket(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """service_reload extracts the service name and calls 'service.reload'."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator: TruenasDataUpdateCoordinator = config_entry.runtime_data
    coordinator.websocket.async_call.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        SERVICE_SERVICE_RELOAD,
        {CONF_ENTITY_ID: "switch.truenas_test_services_cifs"},
        blocking=True,
    )

    kwargs = _last_call_kwargs(coordinator)
    assert kwargs["method"] == "service.reload"
    assert kwargs["params"] == ["cifs"]


# ---------------------------------------------------------------------------
# dataset_snapshot
# ---------------------------------------------------------------------------


async def test_dataset_snapshot_calls_websocket(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """dataset_snapshot extracts the dataset uid and calls 'zfs.snapshot.create'."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # No snapshottask entity exists in the fixtures: register one manually so the
    # uid extraction can resolve it.
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id="Truenas_test-snapshottask-tank/data",
        config_entry=config_entry,
        suggested_object_id="truenas_test_snapshottask",
    )

    coordinator: TruenasDataUpdateCoordinator = config_entry.runtime_data
    coordinator.websocket.async_call.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        SERVICE_DATASET_SNAPSHOT,
        {CONF_ENTITY_ID: entry.entity_id},
        blocking=True,
    )

    kwargs = _last_call_kwargs(coordinator)
    assert kwargs["method"] == "zfs.snapshot.create"
    assert kwargs["params"] == [{"dataset": "tank/data", "name": "manual"}]


# ---------------------------------------------------------------------------
# cloudsync_run
# ---------------------------------------------------------------------------


async def test_cloudsync_run_calls_websocket(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """cloudsync_run extracts the numeric task id and calls 'cloudsync.sync'."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id="Truenas_test-cloudsync-42",
        config_entry=config_entry,
        suggested_object_id="truenas_test_cloudsync",
    )

    coordinator: TruenasDataUpdateCoordinator = config_entry.runtime_data
    coordinator.websocket.async_call.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        SERVICE_CLOUDSYNC_RUN,
        {CONF_ENTITY_ID: entry.entity_id},
        blocking=True,
    )

    kwargs = _last_call_kwargs(coordinator)
    assert kwargs["method"] == "cloudsync.sync"
    assert kwargs["params"] == [42]


# ---------------------------------------------------------------------------
# Routing and validation
# ---------------------------------------------------------------------------


async def test_service_routed_to_the_entity_config_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """With two NAS, a call reaches the NAS owning the entity, not the last loaded."""
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_USER_INPUT, CONF_NAME: "second_nas"},
        unique_id="second_nas",
    )
    second_entry.add_to_hass(hass)
    # Setting up the integration loads both entries.
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert second_entry.state is ConfigEntryState.LOADED

    # Both coordinators share the patched websocket class: give each its own mock.
    first_ws, second_ws = MagicMock(), MagicMock()
    for websocket in (first_ws, second_ws):
        websocket.async_call = AsyncMock()
        websocket.async_close = AsyncMock()
    config_entry.runtime_data.websocket = first_ws
    second_entry.runtime_data.websocket = second_ws

    registry = er.async_get(hass)
    first_entity = registry.async_get_entity_id(
        "switch", DOMAIN, "Truenas_test-service-cifs"
    )
    assert first_entity is not None

    await hass.services.async_call(
        DOMAIN,
        SERVICE_SERVICE_RELOAD,
        {CONF_ENTITY_ID: first_entity},
        blocking=True,
    )

    first_ws.async_call.assert_awaited_once_with(
        method="service.reload", params=["cifs"]
    )
    second_ws.async_call.assert_not_awaited()


async def test_service_rejects_foreign_entity(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """An entity of another integration is rejected."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    foreign = er.async_get(hass).async_get_or_create(
        domain="switch",
        platform="other_integration",
        unique_id="Truenas_test-service-cifs",
        suggested_object_id="foreign_switch",
    )
    coordinator: TruenasDataUpdateCoordinator = config_entry.runtime_data
    coordinator.websocket.async_call.reset_mock()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SERVICE_RELOAD,
            {CONF_ENTITY_ID: foreign.entity_id},
            blocking=True,
        )
    coordinator.websocket.async_call.assert_not_awaited()


@pytest.mark.parametrize(
    ("service", "entity_id"),
    [
        # A pool sensor is not a service entity.
        (SERVICE_SERVICE_RELOAD, "binary_sensor.truenas_test_pool_volume1"),
        # A service switch is not a cloud sync task.
        (SERVICE_CLOUDSYNC_RUN, "switch.truenas_test_services_cifs"),
        # Unknown entity.
        (SERVICE_DATASET_SNAPSHOT, "sensor.does_not_exist"),
    ],
)
async def test_service_rejects_wrong_entity(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
    service: str,
    entity_id: str,
) -> None:
    """An entity of the wrong kind, or unknown, is rejected before any call."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator: TruenasDataUpdateCoordinator = config_entry.runtime_data
    coordinator.websocket.async_call.reset_mock()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, service, {CONF_ENTITY_ID: entity_id}, blocking=True
        )
    coordinator.websocket.async_call.assert_not_awaited()


async def test_service_requires_entity_id(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """The service schema requires an entity_id."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, SERVICE_SERVICE_RELOAD, {}, blocking=True
        )


async def test_service_requires_control_permission(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
    hass_read_only_user: MockUser,
    hass_admin_user: MockUser,
) -> None:
    """Only a user allowed to control the entity reaches the NAS."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    truenas_ws.async_call.reset_mock()

    async def _reload(user_id: str) -> None:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SERVICE_RELOAD,
            {CONF_ENTITY_ID: "switch.truenas_test_services_cifs"},
            blocking=True,
            context=Context(user_id=user_id),
        )

    for user_id in (hass_read_only_user.id, "unknown-user"):
        with pytest.raises(Unauthorized):
            await _reload(user_id)
    truenas_ws.async_call.assert_not_awaited()

    await _reload(hass_admin_user.id)
    truenas_ws.async_call.assert_awaited_once()
