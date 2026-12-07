"""API client for Propane Depot website scraping."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import aiohttp
from bs4 import BeautifulSoup, Tag
from yarl import URL

from .const import LOGIN_URL, TANKS_URL

_LOGGER = logging.getLogger(__name__)
_INTEGER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_NUMBER = rf"([+-]?(?:{_INTEGER}(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
_GALLONS = re.compile(_NUMBER + r"(?:\s*(?:gal\.?|gallons?))?", re.IGNORECASE)
_PERCENT = re.compile(_NUMBER + r"\s*%?")
_PRICE = re.compile(r"(?:\$\s*)?" + _NUMBER)
_GAUGE_NAME = re.compile(r"^tank_gauge_(?:current|percent|max)(\d+)$")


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
        await self._login()
        return True

    async def _login(self) -> BeautifulSoup | None:
        """Verify the session and return the Tanks page if already fetched."""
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
                soup = BeautifulSoup(await resp.text(), "html.parser")
                self._check_portal_response(resp, soup)
                if any(
                    hop.url.path.rstrip("/") == URL(TANKS_URL).path
                    for hop in (*resp.history, resp)
                ):
                    self._verify_tanks_page(resp, soup)
                    return soup
                if self._has_logout_link(resp, soup):
                    return None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PropaneDepotConnectionError(
                f"Failed to connect: {err}"
            ) from err

        return await self._fetch_tanks_page()

    async def _fetch_tanks_page(self) -> BeautifulSoup:
        """Fetch the protected page and verify that the session is signed in."""
        try:
            async with self._session.get(TANKS_URL) as resp:
                self._check_status(resp, "Tanks page")
                soup = BeautifulSoup(await resp.text(), "html.parser")
                self._check_portal_response(resp, soup)
                self._verify_tanks_page(resp, soup)
                return soup
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PropaneDepotConnectionError(
                f"Failed to fetch tanks page: {err}"
            ) from err

    async def get_tanks(self) -> list[TankData]:
        """Authenticate and fetch all tank data."""
        soup = await self._login()
        if soup is None:
            soup = await self._fetch_tanks_page()
        tanks = self._parse_tanks(soup)
        if not tanks:
            raise PropaneDepotConnectionError(
                "No tank gauge inputs found; the website layout or account data "
                "may have changed"
            )
        if not any(
            tank.current_gallons is not None or tank.fill_percentage is not None
            for tank in tanks
        ):
            raise PropaneDepotConnectionError(
                "The Tanks page loaded, but no tank had a readable fill level "
                "in gallons or percent"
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
    def _check_portal_response(resp: aiohttp.ClientResponse, soup: BeautifulSoup) -> None:
        """Detect redirects away from the portal and returned login forms."""
        if resp.url.origin() != URL(TANKS_URL).origin():
            raise PropaneDepotConnectionError("Unexpected redirect away from the portal")
        login_form = soup.select_one(
            'input[name="password_check"], form[action="/login"] input[type="password"], '
            'form[action="login"] input[type="password"]'
        )
        if resp.url.path.rstrip("/") == "/logout" or login_form is not None:
            raise PropaneDepotAuthError("Login rejected or session expired")

    @staticmethod
    def _has_logout_link(resp: aiohttp.ClientResponse, soup: BeautifulSoup) -> bool:
        """Check for the portal's signed-in navigation."""
        origin = re.escape(str(resp.url.origin()))
        logout_link = re.compile(rf"^(?:{origin}/|/|\./)?logout/?(?:[?#].*)?$")
        return soup.find("a", href=logout_link) is not None

    def _verify_tanks_page(
        self, resp: aiohttp.ClientResponse, soup: BeautifulSoup
    ) -> None:
        """Require positive evidence before accepting an ambiguous login."""
        if not (
            soup.find("input", attrs={"name": _GAUGE_NAME})
            or self._has_logout_link(resp, soup)
        ):
            raise PropaneDepotConnectionError(
                "No tank gauge inputs or signed-in navigation on the Tanks page"
            )

    def _parse_tanks(self, soup: BeautifulSoup) -> list[TankData]:
        """Parse all tanks from the /tanks page."""
        tanks: list[TankData] = []

        # Any gauge input can identify the tank and its metadata section.
        gauge_inputs: dict[str, Tag] = {}
        for inp in soup.find_all("input", attrs={"name": True}):
            if match := _GAUGE_NAME.fullmatch(inp["name"]):
                gauge_inputs.setdefault(match.group(1), inp)

        for tank_id, gauge_input in sorted(gauge_inputs.items()):
            tank = self._parse_single_tank(soup, tank_id, gauge_input)
            if _LOGGER.isEnabledFor(logging.DEBUG):
                missing = [
                    field.name for field in fields(tank)
                    if getattr(tank, field.name) is None
                ]
                if missing:
                    _LOGGER.debug(
                        "Tank %s has no readable value for %s", tank_id, ", ".join(missing)
                    )
            tanks.append(tank)

        return tanks

    def _parse_single_tank(
        self, soup: BeautifulSoup, tank_id: str, gauge_input: Tag
    ) -> TankData:
        """Parse data for a single tank from the page."""
        tank = TankData(tank_id=tank_id)

        # Find the collapse section containing this tank's data.
        # The gauge inputs are inside a collapse div, scope all lookups to it.
        section = self._find_tank_section(gauge_input)

        # Gauge data from hidden inputs
        tank.current_gallons = self._get_input_float(soup, f"tank_gauge_current{tank_id}")
        tank.capacity_gallons = self._get_input_float(soup, f"tank_gauge_max{tank_id}")
        tank.fill_percentage = self._get_input_float(
            soup, f"tank_gauge_percent{tank_id}", _PERCENT, maximum=100
        )

        if section is None:
            _LOGGER.debug("Could not find containing section for tank %s", tank_id)
            return tank

        # Tank description
        tank.name = self._get_dd_text(section, "Tank Description")

        # Today's price
        price_text = self._get_dd_text(section, "Today's Price")
        if price_text:
            tank.price_per_gallon = self._parse_number(price_text, _PRICE)

        delivery_dd = self._find_dd(section, "Last Delivery")
        if delivery_dd is not None:
            date_text = self._get_dd_text(delivery_dd, "Date")
            if date_text:
                tank.last_delivery_date = self._parse_date(date_text)
            amount_text = self._get_dd_text(delivery_dd, "Amount")
            if amount_text:
                tank.last_delivery_gallons = self._parse_number(amount_text, _GALLONS)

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

    @classmethod
    def _get_input_float(
        cls,
        soup: BeautifulSoup,
        name: str,
        pattern: re.Pattern[str] = _GALLONS,
        *,
        maximum: int | None = None,
    ) -> float | None:
        """Read a complete gauge value in the expected unit."""
        el = soup.find("input", {"name": name})
        if el is None:
            return None
        return cls._parse_number(el.get("value", ""), pattern, maximum=maximum)

    @staticmethod
    def _find_dd(container: Tag, label: str) -> Tag | None:
        """Return only the value immediately paired with this label."""
        for dt in container.find_all("dt"):
            if dt.get_text(strip=True).lower() == label.lower():
                sibling = dt.find_next_sibling()
                return sibling if sibling and sibling.name == "dd" else None
        return None

    @classmethod
    def _get_dd_text(cls, container: Tag, label: str) -> str | None:
        """Read a labeled definition, keeping boundaries between text nodes."""
        dd = cls._find_dd(container, label)
        return (dd.get_text(" ", strip=True) or None) if dd is not None else None

    @staticmethod
    def _parse_number(
        text: str, pattern: re.Pattern[str], *, maximum: int | None = None
    ) -> float | None:
        """Validate grouping and units before converting the full value."""
        match = pattern.fullmatch(text.strip())
        if match is None:
            return None
        try:
            number = Decimal(match[1].replace(",", ""))
        except InvalidOperation:
            return None
        if number < 0 or (maximum is not None and number > maximum):
            return None
        value = float(number)
        return value if math.isfinite(value) else None

    @staticmethod
    def _parse_date(text: str) -> date | None:
        """Parse a date string like '03/20/2026'."""
        try:
            return datetime.strptime(text.strip(), "%m/%d/%Y").date()
        except (ValueError, TypeError):
            return None
