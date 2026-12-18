"""Tests for the TrueNAS base entity."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.truenas.const import DOMAIN
from custom_components.truenas.entity import _configuration_url


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({CONF_HOST: "nas.lan", CONF_PORT: 443, CONF_SSL: True}, "https://nas.lan"),
        (
            {CONF_HOST: "nas.lan", CONF_PORT: 8443, CONF_SSL: True},
            "https://nas.lan:8443",
        ),
        ({CONF_HOST: "nas.lan", CONF_PORT: 80, CONF_SSL: False}, "http://nas.lan"),
        ({CONF_HOST: "nas.lan", CONF_PORT: 443, CONF_SSL: False}, "http://nas.lan:443"),
        ({CONF_HOST: "fd00::1", CONF_PORT: 443, CONF_SSL: True}, "https://[fd00::1]"),
    ],
)
def test_configuration_url(data: dict, expected: str) -> None:
    """The web UI link follows the TLS setting, host and port of the entry."""
    assert _configuration_url(data) == expected


async def test_system_device_configuration_url(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    truenas_ws: Generator[AsyncMock | MagicMock],
) -> None:
    """The system device links to the configured host over HTTPS."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "truenas-scale"), config_entry.entry_id
    )
    assert device is not None
    assert device.configuration_url == "https://192.168.1.100"
