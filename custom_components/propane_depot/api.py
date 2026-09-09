"""API client for Propane Depot website scraping."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime

import aiohttp
from bs4 import BeautifulSoup, Tag

from .const import LOGIN_URL, TANKS_URL

_LOGGER = logging.getLogger(__name__)


class PropaneDepotAuthError(Exception):
    """Raised when authentication is rejected or the session expires."""


class PropaneDepotConnectionError(Exception):
    """Raised on network errors or unexpected website responses."""


@dataclass
class TankData:
    """Data for a single propane tank."""

    tank_id: str
    name: str | None = None
    current_gallons: float | None = None
    capacity_gallons: float | None = None
    fill_percentage: float | None = None
    price_per_gallon: float | None = None
    last_delivery_date: date | None = None
    last_delivery_gallons: float | None = None


class PropaneDepotClient:
    """HTTP client that scrapes propane tank data from propanedepot.com."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
    ) -> None:
        self._session = session
        self._email = email
        self._password = password

    async def authenticate(self) -> bool:
        """Login to Propane Depot. Returns True on success."""
        payload = {
            "email_check": self._email,
            "password_check": self._password,
            "cmdLogin": "Login",
        }
        try:
            # The token and its session cookie must come from the same session
            # used to submit the login form.
            async with self._session.get(LOGIN_URL) as resp:
                if resp.status != 200:
                    raise PropaneDepotConnectionError(
                        f"Login page returned status {resp.status}"
                    )
                soup = BeautifulSoup(await resp.text(), "html.parser")
                token = soup.find("input", {"name": "csrf_token"})
                if token is None or not token.get("value"):
                    raise PropaneDepotConnectionError(
                        "Login page is missing the CSRF token"
                    )
                payload["csrf_token"] = token["value"]

            async with self._session.post(LOGIN_URL, data=payload) as resp:
                self._check_status(resp, "Login")
                self._check_authenticated(resp, await resp.text())
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PropaneDepotConnectionError(
                f"Failed to connect: {err}"
            ) from err

        return True

    async def get_tanks(self) -> list[TankData]:
        """Authenticate and fetch all tank data."""
        await self.authenticate()

        try:
            async with self._session.get(TANKS_URL) as resp:
                self._check_status(resp, "Tanks page")
                html = await resp.text()
                self._check_authenticated(resp, html)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PropaneDepotConnectionError(
                f"Failed to fetch tanks page: {err}"
            ) from err

        tanks = self._parse_tanks(html)
        if not tanks:
            raise PropaneDepotConnectionError(
                "No tank gauge inputs found; the website layout or account data "
                "may have changed"
            )
        return tanks

    @staticmethod
    def _check_status(resp: aiohttp.ClientResponse, page: str) -> None:
        """Distinguish authentication failures from temporary website errors."""
        if resp.status in (401, 403):
            raise PropaneDepotAuthError(f"{page} rejected authentication")
        if resp.status != 200:
            raise PropaneDepotConnectionError(
                f"{page} returned status {resp.status}"
            )

    @staticmethod
    def _check_authenticated(resp: aiohttp.ClientResponse, html: str) -> None:
        """Reject login/logout redirects and login forms served with HTTP 200."""
        if resp.url.path.rstrip("/") in ("/login", "/logout"):
            raise PropaneDepotAuthError("Login rejected or session expired")
        soup = BeautifulSoup(html, "html.parser")
        if soup.find("input", {"name": "password_check"}) is not None:
            raise PropaneDepotAuthError("Login rejected or session expired")

    def _parse_tanks(self, html: str) -> list[TankData]:
        """Parse all tanks from the /tanks page HTML."""
        soup = BeautifulSoup(html, "html.parser")
        tanks: list[TankData] = []

        # Discover tank IDs from hidden gauge inputs
        tank_ids = set()
        for inp in soup.find_all("input", {"name": re.compile(r"^tank_gauge_current(\d+)$")}):
            match = re.search(r"(\d+)$", inp.get("name", ""))
            if match:
                tank_ids.add(match.group(1))

        if not tank_ids:
            _LOGGER.debug("No tank gauge inputs found on tanks page")

        for tank_id in sorted(tank_ids):
            tank = self._parse_single_tank(soup, tank_id)
            tanks.append(tank)

        return tanks

    def _parse_single_tank(self, soup: BeautifulSoup, tank_id: str) -> TankData:
        """Parse data for a single tank from the page."""
        tank = TankData(tank_id=tank_id)

        # Find the collapse section containing this tank's data.
        # The gauge inputs are inside a collapse div, scope all lookups to it.
        current_input = soup.find("input", {"name": f"tank_gauge_current{tank_id}"})
        section = self._find_tank_section(current_input)

        # Gauge data from hidden inputs
        tank.current_gallons = self._get_input_float(soup, f"tank_gauge_current{tank_id}")
        tank.capacity_gallons = self._get_input_float(soup, f"tank_gauge_max{tank_id}")
        tank.fill_percentage = self._get_input_float(soup, f"tank_gauge_percent{tank_id}")

        if tank.current_gallons is None:
            _LOGGER.debug("Could not parse current gallons for tank %s", tank_id)
        if tank.capacity_gallons is None:
            _LOGGER.debug("Could not parse capacity for tank %s", tank_id)

        if section is None:
            _LOGGER.debug("Could not find containing section for tank %s", tank_id)
            return tank

        # Tank description
        tank.name = self._get_dd_text(section, "Tank Description")

        # Today's price
        price_text = self._get_dd_text(section, "Today's Price")
        if price_text:
            tank.price_per_gallon = self._parse_price(price_text)

        # Last delivery date and amount
        # These are nested: <dt>Last Delivery</dt> contains child <dt>Date</dt> and <dt>Amount</dt>
        delivery_dt = self._find_dt(section, "Last Delivery")
        if delivery_dt:
            delivery_dd = delivery_dt.find_next_sibling("dd")
            if delivery_dd:
                date_text = self._get_dd_text(delivery_dd, "Date")
                if date_text:
                    tank.last_delivery_date = self._parse_date(date_text)

                amount_text = self._get_dd_text(delivery_dd, "Amount")
                if amount_text:
                    tank.last_delivery_gallons = self._parse_gallons(amount_text)

        return tank

    @staticmethod
    def _find_tank_section(input_el: Tag | None) -> Tag | None:
        """Walk up from a hidden input to find the containing collapse div."""
        if input_el is None:
            return None
        parent = input_el
        while parent:
            if isinstance(parent, Tag) and "collapse" in parent.get("class", []):
                return parent
            parent = parent.parent
        return None

    @staticmethod
    def _get_input_float(soup: BeautifulSoup, name: str) -> float | None:
        """Get a float value from a hidden input by name."""
        el = soup.find("input", {"name": name})
        if el and el.get("value"):
            try:
                return float(el["value"])
            except (ValueError, TypeError):
                pass
        return None

    @staticmethod
    def _find_dt(container: Tag, label: str) -> Tag | None:
        """Find a <dt> element by its text content within a container."""
        for dt in container.find_all("dt"):
            if dt.get_text(strip=True).lower() == label.lower():
                return dt
        return None

    @staticmethod
    def _get_dd_text(container: Tag, dt_label: str) -> str | None:
        """Find a <dt> by label and return the text of its next <dd> sibling."""
        for dt in container.find_all("dt"):
            if dt.get_text(strip=True).lower() == dt_label.lower():
                dd = dt.find_next("dd")
                if dd:
                    text = dd.get_text(strip=True)
                    if text:
                        return text
        return None

    @staticmethod
    def _parse_price(text: str) -> float | None:
        """Parse a price string like '$3.040' to a float."""
        cleaned = text.replace("$", "").replace(",", "").strip()
        try:
            return float(cleaned)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _parse_date(text: str) -> date | None:
        """Parse a date string like '03/20/2026'."""
        try:
            return datetime.strptime(text.strip(), "%m/%d/%Y").date()
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _parse_gallons(text: str) -> float | None:
        """Parse a gallons string like '736.30 gallons'."""
        match = re.match(r"([\d,.]+)", text.strip())
        if match:
            try:
                return float(match.group(1).replace(",", ""))
            except (ValueError, TypeError):
                pass
        return None
