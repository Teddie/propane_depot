"""Data update coordinator for Propane Depot."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    PropaneDepotAuthError,
    PropaneDepotClient,
    PropaneDepotConnectionError,
    TankData,
)
from .const import (
    CONF_DEBUG_MODE,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    DEFAULT_DEBUG_MODE,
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

        # Use a dedicated cookie jar per request since auth is cookie-based,
        # but leverage HA's shared connector for SSL context and connection pooling.
        ha_session = async_get_clientsession(self.hass)
        jar = aiohttp.CookieJar()
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)

        try:
            async with aiohttp.ClientSession(
                cookie_jar=jar,
                timeout=timeout,
                connector=ha_session.connector,
                connector_owner=False,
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

        result = {tank.tank_id: tank for tank in tanks}

        if self.config_entry.options.get(CONF_DEBUG_MODE, DEFAULT_DEBUG_MODE):
            _LOGGER.debug(
                "Propane Depot poll complete: %d tank(s) found", len(result)
            )
            for tank_id, tank in result.items():
                _LOGGER.debug(
                    "Tank %s (%s): %.1f/%.1f gal (%.0f%%), $%.3f/gal, "
                    "last delivery: %s (%.1f gal)",
                    tank_id,
                    tank.name or "unnamed",
                    tank.current_gallons or 0,
                    tank.capacity_gallons or 0,
                    tank.fill_percentage or 0,
                    tank.price_per_gallon or 0,
                    tank.last_delivery_date or "N/A",
                    tank.last_delivery_gallons or 0,
                )

        return result
