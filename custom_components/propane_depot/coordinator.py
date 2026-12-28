"""Data update coordinator for Propane Depot."""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    PropaneDepotAuthError,
    PropaneDepotClient,
    PropaneDepotConnectionError,
    TankData,
)
from .auth import AuthState
from .const import (
    CONF_AUTH,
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


def create_session(
    hass: HomeAssistant, *, auto_cleanup: bool = True
) -> aiohttp.ClientSession:
    """Keep the app cookie in each entry's AuthState, isolated from other logins."""
    return async_create_clientsession(
        hass,
        auto_cleanup=auto_cleanup,
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
    )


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

        self._client = PropaneDepotClient(
            create_session(hass),
            config_entry.data[CONF_EMAIL].strip(),
            config_entry.data[CONF_PASSWORD],
            AuthState(**config_entry.data.get(CONF_AUTH, {})),
        )

    async def _async_update_data(self) -> dict[str, TankData]:
        """Fetch data and save changes even if a later request fails."""
        try:
            tanks = await self._client.get_tanks()
        except PropaneDepotAuthError as err:
            raise ConfigEntryAuthFailed("Login failed") from err
        except PropaneDepotConnectionError as err:
            raise UpdateFailed(f"Error fetching data: {err}") from err
        finally:
            auth = asdict(self._client.auth)
            entry = self.config_entry
            if auth != entry.data.get(CONF_AUTH) and self._client.auth.private_key:
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_AUTH: auth}
                )

        result = {tank.tank_id: tank for tank in tanks}

        if self.config_entry.options.get(CONF_DEBUG_MODE, DEFAULT_DEBUG_MODE):
            _LOGGER.debug("Propane Depot poll complete: %d tank(s) found", len(result))
            for tank in result.values():
                _LOGGER.debug(
                    "Tank %s: %s of %s gal (%s%%), price %s, last delivery %s gal on %s",
                    tank.tank_id,
                    tank.current_gallons,
                    tank.capacity_gallons,
                    tank.fill_percentage,
                    tank.price_per_gallon,
                    tank.last_delivery_gallons,
                    tank.last_delivery_date,
                )

        return result
