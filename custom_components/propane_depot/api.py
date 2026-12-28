"""Read Propane Depot tanks with the mobile account API."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import aiohttp

from .auth import AuthState
from .const import APP_TOKEN, BASE_URL, BUILD_TOKEN, SESSION_COOKIE

_INTEGER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_NUMBER = rf"([+-]?(?:{_INTEGER}(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
_GALLONS = re.compile(_NUMBER + r"(?:\s*(?:gal\.?|gallons?))?", re.IGNORECASE)
_PERCENT = re.compile(_NUMBER + r"\s*%?")
_PRICE = re.compile(r"(?:\$\s*)?" + _NUMBER)


class PropaneDepotAuthError(Exception):
    """Raised when the account credentials are rejected."""


class PropaneDepotConnectionError(Exception):
    """Raised on network errors or unexpected API responses."""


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


class _SessionExpired(PropaneDepotConnectionError):
    """A previously authenticated request needs a fresh login."""


class _DeviceKeyRejected(PropaneDepotConnectionError):
    """The server rejected the registered device key during login."""


class PropaneDepotClient:
    """HTTP client with a reusable device identity and login session."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        auth: AuthState,
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self.auth = auth

    async def _post(self, path: str, fields: dict[str, str]) -> dict[str, Any]:
        """Send one form without forwarding credentials through redirects."""
        authenticated = path == "/app_connector"
        form = {
            **fields,
            "app_token": APP_TOKEN,
            "build_token": BUILD_TOKEN,
            "sessionName": self.auth.session_name if authenticated else "",
            "sessionId": self.auth.session_id if authenticated else "",
        }
        headers = {
            "Origin": BASE_URL,
            "Referer": f"{BASE_URL}/app.html",
            "X-Requested-With": "com.myfuelportal.propane.depot",
        }
        try:
            async with self._session.post(
                f"{BASE_URL}{path}?is_app=1",
                data=form,
                headers=headers,
                cookies={SESSION_COOKIE: self.auth.cookie} if authenticated else None,
                allow_redirects=False,
            ) as response:
                if response.status in (401, 403):
                    if authenticated:
                        raise _SessionExpired("Account session rejected")
                    if path == "/login":
                        raise PropaneDepotAuthError("Login rejected")
                if response.status != 200:
                    raise PropaneDepotConnectionError(
                        f"{path} returned HTTP {response.status}"
                    )
                data = await response.json()
                cookie = response.cookies.get(SESSION_COOKIE)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise PropaneDepotConnectionError(f"Unable to read {path}") from err

        if not isinstance(data, dict):
            raise PropaneDepotConnectionError(f"Invalid response from {path}")
        if authenticated and (
            data.get("logged_in") in (0, "0")
            or data.get("session_expired") in (1, "1")
            or data.get("error")
            in ("session_expired", "invalid_session", "not_logged_in")
        ):
            raise _SessionExpired("Account session expired")

        if path == "/login":
            if data.get("ts_expired") in (1, "1"):
                raise PropaneDepotConnectionError("Login signature timestamp expired")
            if data.get("bad_sig") in (1, "1") or data.get("error") in (
                "bad_sig",
                "invalid_pubkey",
                "key_revoked",
            ):
                raise _DeviceKeyRejected("Device key rejected")
            if data.get("logged_in") in (0, "0"):
                raise PropaneDepotAuthError("Login rejected")
            if not (
                data.get("logged_in") in (1, "1")
                and data.get("session_name")
                and data.get("session_id")
                and cookie
                and cookie.value
            ):
                raise PropaneDepotConnectionError("Incomplete login response")
            self.auth.session_name = data["session_name"]
            self.auth.session_id = data["session_id"]
        if cookie and (authenticated or path == "/login"):
            try:
                lifetime = int(cookie["max-age"] or 1200)
            except ValueError:
                raise PropaneDepotConnectionError("Invalid cookie lifetime") from None
            self.auth.cookie = cookie.value
            self.auth.expires_at = time.time() + lifetime
        return data

    async def _action(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        path = "/app_connector_anon" if action == "LOG_DEVICE" else "/app_connector"
        return await self._post(
            path, {"json": json.dumps({"action": action, "payload": payload})}
        )

    async def _register_device(self) -> None:
        payload = await asyncio.to_thread(self.auth.registration_payload)
        result = await self._action("LOG_DEVICE", payload)
        if any(
            result.get(flag) in (1, "1")
            for flag in ("bad_sig", "ts_expired", "hashes_didnt_match")
        ):
            raise PropaneDepotConnectionError("Device registration rejected")
        if result.get("key_registered_id"):
            self.auth.key_id = str(result["key_registered_id"])
        if not self.auth.key_id or not result.get("device_id"):
            raise PropaneDepotConnectionError("Incomplete device registration")
        self.auth.device_id = str(result["device_id"])

    async def _login(self) -> None:
        form = await asyncio.to_thread(
            self.auth.login_form, self._email, self._password
        )
        await self._post("/login", form)

    async def authenticate(self) -> None:
        """Force a signed login, replacing a rejected stored key at most once."""
        self.auth.clear_session()
        if self.auth.key_id and self.auth.device_id:
            try:
                await self._login()
                return
            except _DeviceKeyRejected:
                self.auth.clear_device()
        await self._register_device()
        await self._login()

    async def get_tanks(self) -> list[TankData]:
        """Refresh an expired session once and repeat the read if necessary."""
        if self.auth.session_valid:
            try:
                return await self._fetch_tanks()
            except _SessionExpired:
                pass
        await self.authenticate()
        try:
            return await self._fetch_tanks()
        except _SessionExpired:
            self.auth.clear_session()
            raise

    async def _fetch_tanks(self) -> list[TankData]:
        data = await self._action(
            "FETCH_USER_INFO_REQUEST",
            {"savingOnDevice": False, "setPin": False, "membershipToken": False},
        )
        info = data.get("membership_info")
        accounts = info.get("membership_accounts") if isinstance(info, dict) else None
        if not isinstance(accounts, dict) or not accounts:
            raise PropaneDepotConnectionError("Missing membership accounts")

        tanks = []
        for number, account in accounts.items():
            if not isinstance(account, dict):
                raise PropaneDepotConnectionError("Invalid membership account")
            response = await self._action(
                "GET_ALL_TANKS", {"currentAccountNumber": number, "tankPage": True}
            )
            details = _by_number(account.get("setUpDisplayField") or [])
            listing = _by_number(response.get("tanks"))
            for tank_id, tank in listing.items():
                parsed = _parse_tank(tank_id, tank, details.get(tank_id, {}))
                if response.get("skip_price") in (1, "1"):
                    parsed.price_per_gallon = None
                tanks.append(parsed)

        if not tanks:
            raise PropaneDepotConnectionError("No tanks returned by Propane Depot")
        if not any(
            tank.current_gallons is not None or tank.fill_percentage is not None
            for tank in tanks
        ):
            raise PropaneDepotConnectionError("No tank had a readable fill level")
        return tanks


def _by_number(rows: Any) -> dict[str, dict[str, Any]]:
    """Index the tank records within one membership account."""
    if not isinstance(rows, list):
        raise PropaneDepotConnectionError("Invalid tank list")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("tank_number") in (None, ""):
            raise PropaneDepotConnectionError("Missing tank number")
        result[str(row["tank_number"])] = row
    return result


def _parse_tank(tank_id: str, tank: dict[str, Any], detail: dict[str, Any]) -> TankData:
    """Combine current readings and prices with the matching delivery details."""
    name = tank.get("nickname") or tank.get("description")
    name = name.strip() if isinstance(name, str) else None
    gallons = percentage = None
    if tank.get("has_current_level") not in (0, "0"):
        gallons = _number(tank.get("current_level"), _GALLONS)
        if gallons is None:
            gallons = _number(detail.get("quantity_in_tank"), _GALLONS)
        percentage = _number(detail.get("percent_in_tank"), _PERCENT, maximum=100)
    capacity = _number(tank.get("tank_capacity"), _GALLONS)
    if capacity is None:
        capacity = _number(
            detail.get("Tank_Capacity") or detail.get("tank_size"), _GALLONS
        )
    price = _number(tank.get("price"), _PRICE)
    if price is None:
        price = _number(tank.get("todayprice"), _PRICE)
    if price is None:
        price = _number(detail.get("current_delivery_price"), _PRICE)
    try:
        delivered = datetime.strptime(
            detail.get("last_delivery_date"), "%m/%d/%Y"
        ).date()
    except (ValueError, TypeError):
        delivered = None
    return TankData(
        tank_id=tank_id,
        name=name or None,
        current_gallons=gallons,
        capacity_gallons=capacity,
        fill_percentage=percentage,
        price_per_gallon=price,
        last_delivery_date=delivered,
        last_delivery_gallons=_number(detail.get("last_delivery_quantity"), _GALLONS),
    )


def _number(
    raw: Any, pattern: re.Pattern[str], *, maximum: int | None = None
) -> float | None:
    """Validate grouping and units before converting the full value."""
    match = pattern.fullmatch(str(raw).strip())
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
