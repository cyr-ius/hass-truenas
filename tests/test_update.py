"""Tests for TrueNAS update entities."""

import asyncio
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from truenaspy import TruenasException

from custom_components.truenas.coordinator import TruenasDataUpdateCoordinator
from custom_components.truenas.update import (
    RESOURCE_LIST,
    RESOURCE_LIST_25_10,
    UpdateAppSensor,
    UpdateSensor,
)

SYSTEM_EID = "update.truenas_test_system_firmware"
APP_EID = "update.truenas_test_apps_transmission"


# ---------------------------------------------------------------------------
# Platform setup
# ---------------------------------------------------------------------------


async def test_update_setup_creates_system_and_app_entities(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """async_setup_entry creates the System entity as well as the Apps entities."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(SYSTEM_EID) is not None
    assert hass.states.get(APP_EID) is not None


# ---------------------------------------------------------------------------
# System update — versions and state
# ---------------------------------------------------------------------------


async def test_system_update_versions(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """The System entity exposes the installed version and the available version."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(SYSTEM_EID)
    assert state.attributes["installed_version"] == "25.10.3.1"
    assert state.attributes["latest_version"] == "25.10.4"
    # An update is available → state 'on'.
    assert state.state == "on"


async def test_system_in_progress_reflects_download_percent(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """in_progress reflects the download percent from the update.status event."""
    entity = UpdateSensor(coordinator, RESOURCE_LIST_25_10[0])
    # The fixture's update.status event carries a percent of 0.
    assert entity.in_progress == 0


async def test_system_update_unique_id(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """The System update entity's unique_id is built correctly."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entry = registry.async_get(SYSTEM_EID)
    assert entry is not None
    assert entry.unique_id == "Truenas_test-system_update"


# ---------------------------------------------------------------------------
# System update — installation
# ---------------------------------------------------------------------------


def _mock_system_job(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
    *,
    error: Exception | None = None,
) -> list[str]:
    """Mock the websocket so that `update.run` starts a job that succeeds.

    Return the list (filled during the install) of the called methods.
    """
    captured: dict[str, Any] = {}
    methods: list[str] = []

    async def fake_subscribe(collection: str, cb: Any) -> None:
        captured[collection] = cb

    async def fake_call(method: str | None = None, params: Any = None) -> Any:
        methods.append(method)
        if error is not None:
            raise error

        async def _fire() -> None:
            # Let async_call return and assign job_id before firing the event.
            await asyncio.sleep(0)
            # An event for another job must be ignored.
            await captured["core.get_jobs"](
                {
                    "fields": {
                        "id": 1,
                        "state": "SUCCESS",
                        "arguments": [{"password": "other-job-secret"}],
                    }
                }
            )
            await captured["core.get_jobs"](
                {"fields": {"id": 42, "state": "SUCCESS", "progress": {"percent": 50}}}
            )

        hass.async_create_task(_fire())
        return 42

    coordinator.websocket.async_subscribe = AsyncMock(side_effect=fake_subscribe)
    coordinator.websocket.async_unsubscribe = AsyncMock()
    coordinator.websocket.async_call = AsyncMock(side_effect=fake_call)
    return methods


async def test_system_update_install_calls_websocket(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The System install calls 'update.run' and tracks the job until it ends."""
    entity = UpdateSensor(coordinator, RESOURCE_LIST_25_10[0])
    entity.hass = hass
    methods = _mock_system_job(hass, coordinator)

    with (
        patch.object(UpdateSensor, "async_write_ha_state"),
        patch.object(coordinator, "async_refresh", new=AsyncMock()) as refresh,
        caplog.at_level("DEBUG", logger="custom_components.truenas.update"),
    ):
        await entity.async_install(None, False)

    # Events of other jobs (and their arguments) are never logged.
    assert "update.run job 42" in caplog.text
    assert "other-job-secret" not in caplog.text

    assert methods == ["update.run"]
    coordinator.websocket.async_call.assert_awaited_once_with(
        method="update.run", params=[{"reboot": True}]
    )
    coordinator.websocket.async_unsubscribe.assert_awaited_once_with("core.get_jobs")
    refresh.assert_awaited_once()
    assert entity._install_progress is False


async def test_system_update_install_truenas_exception_is_caught(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """A TruenasException is caught; the job is cleaned up and data refreshed."""
    entity = UpdateSensor(coordinator, RESOURCE_LIST_25_10[0])
    entity.hass = hass
    _mock_system_job(hass, coordinator, error=TruenasException("update failed"))

    with (
        patch.object(UpdateSensor, "async_write_ha_state"),
        patch.object(coordinator, "async_refresh", new=AsyncMock()) as refresh,
    ):
        # Must not raise an exception.
        await entity.async_install(None, False)

    coordinator.websocket.async_unsubscribe.assert_awaited_once_with("core.get_jobs")
    refresh.assert_awaited_once()
    assert entity._install_progress is False


# ---------------------------------------------------------------------------
# App update — state and versions
# ---------------------------------------------------------------------------


async def test_app_update_off_when_no_upgrade(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """An app with no available update is in the 'off' state."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(APP_EID)
    assert state.state == "off"
    assert state.attributes["installed_version"] == "1.3.8"


async def test_app_update_unique_id(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """The App update entity's unique_id includes the app uid."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entry = registry.async_get(APP_EID)
    assert entry is not None
    assert entry.unique_id == "Truenas_test-app_update-transmission"


# ---------------------------------------------------------------------------
# App update — latest_version / release_summary logic (unit tests)
# ---------------------------------------------------------------------------


def _make_app_entity(
    coordinator: TruenasDataUpdateCoordinator, device_data: dict[str, Any]
) -> UpdateAppSensor:
    """Build an UpdateAppSensor with a controlled device_data."""
    entity = UpdateAppSensor(coordinator, RESOURCE_LIST[0], device_data["id"])
    entity.device_data = device_data
    return entity


async def test_app_latest_version_upgrade_available(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """upgrade_available → latest_version returns latest_version."""
    entity = _make_app_entity(
        coordinator,
        {
            "id": "foo",
            "version": "1.0",
            "upgrade_available": True,
            "latest_version": "2.0",
        },
    )
    assert entity.latest_version == "2.0"


async def test_app_latest_version_image_update(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """image_updates_available → latest_version returns 'New image available'."""
    entity = _make_app_entity(
        coordinator,
        {
            "id": "foo",
            "version": "1.0",
            "upgrade_available": False,
            "image_updates_available": True,
        },
    )
    assert entity.latest_version == "New image available"


async def test_app_latest_version_no_update(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """No update → latest_version == installed version."""
    entity = _make_app_entity(
        coordinator,
        {
            "id": "foo",
            "version": "1.0",
            "upgrade_available": False,
            "image_updates_available": False,
        },
    )
    assert entity.latest_version == "1.0"


async def test_app_release_summary_changelog(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """release_summary prefers the version_details changelog."""
    entity = _make_app_entity(
        coordinator,
        {
            "id": "foo",
            "version": "1.0",
            "version_details": {"changelog": "notes ici"},
            "metadata": {"description": "desc"},
        },
    )
    assert entity.release_summary == "notes ici"


async def test_app_release_summary_fallback_description(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """release_summary falls back to metadata.description without a changelog."""
    entity = _make_app_entity(
        coordinator,
        {"id": "foo", "version": "1.0", "metadata": {"description": "desc"}},
    )
    assert entity.release_summary == "desc"


# ---------------------------------------------------------------------------
# App update — installation (job flow)
# ---------------------------------------------------------------------------


async def _run_app_install(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
    device_data: dict[str, Any],
) -> list[str]:
    """Run async_install driving the job/deploy flow and return the called methods."""
    entity = _make_app_entity(coordinator, device_data)
    entity.hass = hass

    captured: dict[str, Any] = {}
    methods: list[str] = []

    async def fake_subscribe(collection: str, cb: Any) -> None:
        captured[collection] = cb

    async def fake_unsubscribe(collection: str) -> None:
        return None

    async def fake_call(method: str | None = None, params: Any = None) -> Any:
        methods.append(method)
        if method in ("app.upgrade", "app.pull_images"):

            async def _fire() -> None:
                # Let async_call return and assign job_id before firing the
                # event (HA tasks start eagerly).
                await asyncio.sleep(0)
                await captured["core.get_jobs"](
                    {
                        "fields": {
                            "id": 99,
                            "state": "SUCCESS",
                            "progress": {"percent": 50},
                        }
                    }
                )

            hass.async_create_task(_fire())
            return 99
        return []

    coordinator.websocket.async_subscribe = AsyncMock(side_effect=fake_subscribe)
    coordinator.websocket.async_unsubscribe = AsyncMock(side_effect=fake_unsubscribe)
    coordinator.websocket.async_call = AsyncMock(side_effect=fake_call)

    with (
        patch.object(UpdateAppSensor, "async_write_ha_state"),
        patch.object(coordinator, "async_refresh", new=AsyncMock()),
    ):
        await entity.async_install(None, False)

    return methods


async def test_app_install_upgrade_calls_app_upgrade(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """upgrade_available → the install calls 'app.upgrade'."""
    methods = await _run_app_install(
        hass,
        coordinator,
        {
            "id": "foo",
            "version": "1.0",
            "state": "RUNNING",
            "upgrade_available": True,
            "image_updates_available": False,
        },
    )
    assert "app.upgrade" in methods


async def test_app_install_image_update_calls_pull_images(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """image_updates_available → the install calls 'app.pull_images'."""
    methods = await _run_app_install(
        hass,
        coordinator,
        {
            "id": "foo",
            "version": "1.0",
            "state": "RUNNING",
            "upgrade_available": False,
            "image_updates_available": True,
        },
    )
    assert "app.pull_images" in methods


async def test_app_install_no_update_does_nothing(
    hass: HomeAssistant,
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """No update → the install triggers no upgrade call."""
    methods = await _run_app_install(
        hass,
        coordinator,
        {
            "id": "foo",
            "version": "1.0",
            "state": "RUNNING",
            "upgrade_available": False,
            "image_updates_available": False,
        },
    )
    assert "app.upgrade" not in methods
    assert "app.pull_images" not in methods


# ---------------------------------------------------------------------------
# System update — legacy version path (<= 25.10.0) and beta handling
# ---------------------------------------------------------------------------


def _make_system_entity(
    coordinator: TruenasDataUpdateCoordinator,
    installed: str,
    device_data: dict[str, Any],
) -> UpdateSensor:
    """Build a System UpdateSensor with a controlled installed version/device_data."""
    entity = UpdateSensor(coordinator, RESOURCE_LIST_25_10[0])
    coordinator.data["system_infos"]["version"] = installed
    entity.device_data = device_data
    return entity


async def test_system_legacy_latest_version_available(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """Legacy path (<= 25.10.0) reads the new version from '0.new.version'."""
    entity = _make_system_entity(
        coordinator, "25.10.0", {"0": {"new": {"version": "25.10.1"}}}
    )
    assert entity.latest_version == "25.10.1"


async def test_system_legacy_latest_version_fallback(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """Legacy path without a pending version falls back to the installed one."""
    entity = _make_system_entity(coordinator, "25.10.0", {})
    assert entity.latest_version == "25.10.0"


async def test_system_latest_version_beta_excluded(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """A beta version is ignored when check_dev_version is disabled."""
    entity = _make_system_entity(
        coordinator,
        "26.0.0",
        {"status": {"new_version": {"version": "26.1.0-BETA"}}},
    )
    assert entity.latest_version == "26.0.0"


async def test_system_in_progress_legacy_running(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """Legacy in_progress is True when the update state is RUNNING."""
    entity = _make_system_entity(
        coordinator, "25.10.0", {"update_available": {"state": "RUNNING"}}
    )
    assert entity.in_progress is True


async def test_system_in_progress_false_without_percent(
    coordinator: TruenasDataUpdateCoordinator,
) -> None:
    """in_progress is False when no download percent is reported anywhere."""
    coordinator.data["events"]["update_status"] = {}
    entity = _make_system_entity(coordinator, "26.0.0", {})
    assert entity.in_progress is False
