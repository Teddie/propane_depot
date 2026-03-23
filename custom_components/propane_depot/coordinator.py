"""Data update coordinator for Propane Depot."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    PropaneDepotAuthError,
    PropaneDepotClient,
    PropaneDepotConnectionError,
    TankData,
)
from .const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    REQUEST_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)


class PropaneDepotCoordinator(DataUpdateCoordinator[dict[str, TankData]]):
    """Coordinator to fetch propane tank data."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize coordinator."""
        scan_hours = config_entry.options.get(
            CONF_SCAN_INTERVAL,
            int(DEFAULT_SCAN_INTERVAL.total_seconds() / 3600),
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=timedelta(hours=scan_hours),
        )

    async def _async_update_data(self) -> dict[str, TankData]:
        """Fetch data from Propane Depot."""
        email = self.config_entry.data[CONF_EMAIL]
        password = self.config_entry.data[CONF_PASSWORD]

        jar = aiohttp.CookieJar()
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)

        try:
            async with aiohttp.ClientSession(
                cookie_jar=jar, timeout=timeout
            ) as session:
                client = PropaneDepotClient(session, email, password)
                tanks = await client.get_tanks()
        except PropaneDepotAuthError as err:
            raise ConfigEntryAuthFailed("Login failed") from err
        except (
            PropaneDepotConnectionError,
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ) as err:
            raise UpdateFailed(f"Error fetching data: {err}") from err

        return {tank.tank_id: tank for tank in tanks}
