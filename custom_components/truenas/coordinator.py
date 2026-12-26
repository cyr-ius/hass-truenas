"""Coordinator platform."""

import logging
from collections import Counter
from datetime import timedelta
from typing import Any

from aiohttp import WebSocketError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.redact import async_redact_data
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from packaging import version
from truenaspy import TruenasException, TruenasWebsocket

from .const import DOMAIN, TO_REDACT
from .helpers import finditem

_LOGGER = logging.getLogger(__name__)
SCAN_INTERVAL = 60

type TruenasConfigEntry = ConfigEntry[TruenasDataUpdateCoordinator]


class TruenasDataUpdateCoordinator(DataUpdateCoordinator):
    """Define an object to fetch data."""

    config_entry: TruenasConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: TruenasConfigEntry) -> None:
        """Class to manage fetching Truenas data API."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=timedelta(seconds=SCAN_INTERVAL),
        )
        self.unsub: CALLBACK_TYPE | None = None
        self._events = {}
        self.websocket: TruenasWebsocket

    async def _async_setup(self) -> None:
        """Start Truenas connection."""

        self.websocket = TruenasWebsocket(
            self.config_entry.data[CONF_HOST],
            self.config_entry.data[CONF_PORT],
            use_tls=self.config_entry.data[CONF_SSL],
            verify_ssl=self.config_entry.data[CONF_VERIFY_SSL],
            session=async_create_clientsession(self.hass),
        )

        self._setup_websocket_monitoring()
        # Also runs when the first refresh fails: a retry creates a new websocket.
        self.config_entry.async_on_unload(self._async_close_websocket)

    async def _async_close_websocket(self) -> None:
        """Close the websocket when the config entry is unloaded."""
        if self.unsub is not None:
            self.unsub()
            self.unsub = None
        await self.websocket.async_close()

    async def _ensure_connection(self) -> None:
        """Ensure websocket is connected."""
        if self.websocket.is_connected:
            return

        try:
            await self.websocket.async_connect(
                self.config_entry.data[CONF_USERNAME],
                self.config_entry.data[CONF_PASSWORD],
            )
        except WebSocketError as error:
            self.logger.error("Error connecting to WebSocket: %s", error)
            raise UpdateFailed(f"WebSocket connection failed: {error}") from error
        else:
            await self._websockets_events_subscribers()

    @callback
    def _setup_websocket_monitoring(self) -> None:
        """Setup WebSocket monitoring and cleanup."""

        async def close_websocket(_: Event) -> None:
            """Close WebSocket on HA shutdown."""
            # A one-time listener is removed by HA when it fires: calling
            # unsub() here would try to remove it twice.
            self.unsub = None
            await self.websocket.async_close()

        # Cleanup sur shutdown
        self.unsub = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, close_websocket
        )

    async def _async_call(
        self, method: str, params: list | None = None, critical: bool = True
    ) -> Any:
        """Call a method on the websocket."""
        try:
            return await self.websocket.async_call(method=method, params=params)
        except TruenasException as error:
            if critical:
                raise UpdateFailed(
                    f"Critical API call {method} failed: {error}"
                ) from error

            self.logger.warning("Non-critical call %s failed, continuing", method)
            return {}

    async def _async_update_data(self) -> dict:
        """Update data."""
        await self._ensure_connection()

        try:
            return await self._fetch_data()
        except TruenasException as error:
            raise UpdateFailed(error) from error

    async def _fetch_data(self) -> dict[str, Any]:
        """Fetch data."""

        # FETCH system infos to check version
        system_infos = await self._async_call("system.info")
        data: dict[str, Any] = {"system_infos": system_infos}

        # Fetch network interfaces
        interfaces = await self._async_call("interface.query")
        data["interfaces"] = list(
            filter(lambda x: "mac" not in x.get("name", ""), interfaces)
        )

        # Fetch network statistics
        net_stats = finditem(self._events, "reporting_realtime.interfaces", {})
        data["netstats"] = [
            {
                "name": iface.get("name"),
                "statistics": net_stats.get(iface.get("name"), {}),
            }
            for iface in data["interfaces"]
        ]

        # Fetch snapshots
        snapshots = (
            await self._async_call(
                method="zfs.snapshot.query",
                params=[
                    [
                        ["pool", "!=", "boot-pool"],
                        ["pool", "!=", "freenas-boot"],
                    ],
                    {"select": ["dataset", "snapshot_name", "pool"]},
                ],
            ),
        )
        data["snapshots"] = [
            {"name": k, "count": v}
            for k, v in Counter(
                s.get("pool") for s in snapshots[0] if len(snapshots) > 0
            ).items()
        ]

        # Fetch disks data
        data["disks"] = await self._async_call("disk.details")

        if version.parse(system_infos["version"]) <= version.parse("25.10.0"):

            async def disktemps() -> list[dict[str, Any] | None]:
                """Fetch disks data for versions < 25.10.0."""
                disktemps = []

                all_disks = {
                    disk.get("identifier"): disk
                    for disk in data["disks"].get("used", [])
                    + data["disks"].get("unused", [])
                }

                netdata = await self._async_call(
                    "reporting.netdata_graph", ["disktemp"]
                )
                for disktemp in netdata:
                    identifier = disktemp.get("identifier", "")
                    ids = identifier.split("|")
                    if len(ids) == 3:
                        disk_id = ids[2].strip()
                        disk = all_disks.get(disk_id)
                        if disk:
                            temp = round(
                                finditem(
                                    disktemp,
                                    "aggregations.mean.temperature_value",
                                    0,
                                ),
                                2,
                            )
                            disktemps.append(
                                {"name": disk["name"], "temperature": temp}
                            )
                return disktemps

            data["update_available"] = await self._async_call("update.check_available")
            data["update_infos"] = await self._async_call("update.get_pending")
            data["smartdisks"] = await self._async_call("smart.test.results")
            data["disks_temperatures"] = await disktemps()
            data["virtualmachines"] = await self._async_call("virt.instance.query")

        if version.parse(system_infos["version"]) >= version.parse("25.10.0"):
            data["update_available"] = await self._async_call(
                "update.available_versions"
            )
            data["update_infos"] = await self._async_call("update.status")
            data["disks_temperatures"] = [
                {"name": k, "temperature": v}
                for k, v in (await self._async_call("disk.temperatures")).items()
            ]
            data["virtualmachines"] = await self._async_call("vm.query")

        other_data = {
            "apps": await self._async_call("app.query", critical=False),
            "datasets": await self._async_call("pool.dataset.details", critical=False),
            "pools": await self._async_call("pool.query", critical=False),
            "services": await self._async_call("service.query", critical=False),
            "replications": await self._async_call("replication.query", critical=False),
            "cloudsync": await self._async_call("cloudsync.query", critical=False),
            "snapshottasks": await self._async_call(
                "pool.snapshottask.query", critical=False
            ),
            "rsynctasks": await self._async_call("rsynctask.query", critical=False),
            "events": self._events,
        }

        data.update(other_data)
        if _LOGGER.isEnabledFor(logging.DEBUG):
            # Task payloads (cloudsync, replication, rsync) embed credentials:
            # never log them unredacted.
            _LOGGER.debug("Truenas Data: %s", async_redact_data(data, TO_REDACT))

        return data

    async def _websockets_events_subscribers(self) -> None:
        """Subscribe to WebSocket events."""
        await self.websocket.async_subscribe(
            "reporting.realtime", self._make_event_callback(scalar=True, notify=True)
        )
        await self.websocket.async_subscribe("alert.list", self._make_event_callback())
        await self.websocket.async_subscribe(
            "update.status", self._make_event_callback(scalar=True, notify=True)
        )
        await self.websocket.async_subscribe(
            "app.query", self._make_event_callback(scalar=False, notify=True)
        )

    def _make_event_callback(self, scalar: bool = False, notify: bool = False):
        """Return a WebSocket event callback configured for the given storage mode."""

        async def _callback(data: dict) -> None:
            if not (name := data.get("collection")) or not (msg := data.get("msg")):
                return
            name = name.replace(".", "_")
            msg = msg.upper()
            fields = data.get("fields", {})

            if scalar:
                if msg in ("ADDED", "CHANGED"):
                    self._events[name] = fields
                elif msg == "REMOVED":
                    self._events.pop(name, None)
            else:
                if name not in self._events:
                    self._events[name] = []
                if msg == "ADDED":
                    self._events[name].append(fields)
                elif msg == "REMOVED":
                    id_ = data.get("id")
                    self._events[name] = [
                        e for e in self._events[name] if e.get("id") != id_
                    ]
                elif msg == "CHANGED":
                    if (id_ := data.get("id")) is None:
                        self._events[name] = fields
                    else:
                        for i, event in enumerate(self._events.get(name, [])):
                            if event.get("id") == id_:
                                self._events[name][i] = fields
                                break

            if notify and self.data is not None:
                self.async_set_updated_data(self.data)

        return _callback
