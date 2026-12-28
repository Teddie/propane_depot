"""Exercise the app protocol against a local server without Home Assistant."""

import hashlib
import importlib
import importlib.util
import json
import sys
import unittest
from base64 import b64decode
from dataclasses import asdict
from datetime import date
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

# Home Assistant's pytest harness blocks sockets by default. The standalone
# unittest suite only needs aiohttp and cryptography.
if importlib.util.find_spec("pytest_socket") is not None:
    import pytest

    pytestmark = pytest.mark.usefixtures("socket_enabled")

# Load the client without executing the integration's Home Assistant setup.
PACKAGE = "propane_depot_api_tests"
package = ModuleType(PACKAGE)
package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "custom_components/propane_depot")
]
sys.modules[PACKAGE] = package
api = importlib.import_module(f"{PACKAGE}.api")

EMAIL = "test@example.com"
PASSWORD = "test-password"
USER_INFO = "FETCH_USER_INFO_REQUEST"
TANKS = "GET_ALL_TANKS"


class ClientTests(unittest.IsolatedAsyncioTestCase):
    """Verify signed forms, cookie/session reuse and response validation."""

    async def asyncSetUp(self):
        self.calls = []
        self.logins = []
        self.registrations = []
        self.overrides = {}
        self.accounts = {
            "100": {
                "setUpDisplayField": [
                    {
                        "tank_number": "123",
                        "percent_in_tank": "35.00",
                        "last_delivery_date": "07/23/2026",
                        "last_delivery_quantity": "606.80",
                    }
                ]
            }
        }
        self.tanks = {
            "100": [
                {
                    "tank_number": "123",
                    "current_level": "350.00",
                    "tank_capacity": "1,000",
                    "description": "Test Tank",
                    "nickname": "",
                    "price": 2.49,
                }
            ]
        }
        app = web.Application()
        app.router.add_post("/{path}", self.handle_request)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base_url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        patcher = patch.object(api, "BASE_URL", base_url)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        self.addAsyncCleanup(self.session.close)
        self.auth = api.AuthState()
        self.client = api.PropaneDepotClient(self.session, EMAIL, PASSWORD, self.auth)

    async def handle_request(self, request):
        self.assertEqual(request.query["is_app"], "1")
        form = await request.post()
        self.assertEqual(form["app_token"], api.APP_TOKEN)
        self.assertEqual(form["build_token"], api.BUILD_TOKEN)
        if request.path == "/app_connector":
            self.assertEqual(form["sessionName"], "store_session")
            self.assertEqual(form["sessionId"], f"session-{len(self.logins)}")
            self.assertEqual(
                request.cookies[api.SESSION_COOKIE], f"cookie-{len(self.logins)}"
            )
        else:
            self.assertEqual((form["sessionName"], form["sessionId"]), ("", ""))
            self.assertNotIn(api.SESSION_COOKIE, request.cookies)
        if request.path == "/login":
            action = form["action"]
            self.logins.append(form)
        else:
            body = json.loads(form["json"])
            action, payload = body["action"], body["payload"]
            if action == "LOG_DEVICE":
                self.registrations.append(payload)
        self.calls.append(action)
        if self.overrides.get(action):
            item = self.overrides[action].pop(0)
            return item if isinstance(item, web.Response) else web.json_response(item)
        if action == "LOG_DEVICE":
            self.assertEqual(request.path, "/app_connector_anon")
            return web.json_response({"key_registered_id": 7, "device_id": 9})
        if action == "login":
            self.assertEqual(form["username"], EMAIL)
            self.assertEqual(form["password"], PASSWORD)
            self.assertEqual((form["pubkey_id"], form["deviceId"]), ("7", "9"))
            response = web.json_response(
                {
                    "logged_in": 1,
                    "session_name": "store_session",
                    "session_id": f"session-{len(self.logins)}",
                }
            )
            response.set_cookie(
                api.SESSION_COOKIE, f"cookie-{len(self.logins)}", max_age=1200
            )
            return response
        if action == USER_INFO:
            self.assertEqual(
                payload,
                {"membershipToken": False, "savingOnDevice": False, "setPin": False},
            )
            return web.json_response(
                {"membership_info": {"membership_accounts": self.accounts}}
            )
        self.assertEqual(action, TANKS)
        self.assertIs(payload["tankPage"], True)
        return web.json_response({"tanks": self.tanks[payload["currentAccountNumber"]]})

    async def test_signatures_and_all_six_fields(self):
        self.assertEqual(
            await self.client.get_tanks(),
            [
                api.TankData(
                    "123", "Test Tank", 350, 1000, 35, 2.49, date(2026, 7, 23), 606.8
                )
            ],
        )
        self.assertEqual(self.calls, ["LOG_DEVICE", "login", USER_INFO, TANKS])
        device = self.registrations[0]
        self.assertRegex(device["uuid"], "^[a-zA-Z0-9]{22}$")
        self.assertEqual(device["uuid"], device["info"]["uuid"])
        self.assertEqual(device["registerKey"], "1")
        info = ",".join(f"{k}={v}" for k, v in sorted(device["info"].items()))
        self.assertEqual(device["hash"], hashlib.sha256(info.encode()).hexdigest())
        n, e, bits = device["pub"].split("!")
        self.assertEqual((e, bits), ("AQAB", "1024"))
        public = rsa.RSAPublicNumbers(
            65537, int.from_bytes(b64decode(n), "big")
        ).public_key()
        self.assertEqual(public.key_size, 1024)
        login = self.logins[0]
        self.assertNotEqual(device["nonce"], login["nonce"])
        for form, fields in (
            (device, ["ts", "hash", "pub", "uuid"]),
            (login, ["username", "password", "app_token", "build_token"]),
        ):
            self.assertRegex(form["nonce"], "^[a-zA-Z0-9]{16}$")
            message = "!".join(str(form[key]) for key in ["nonce", *fields])
            if form is login:
                message += "!0"
            public.verify(
                b64decode(form["sig"]),
                message.encode(),
                padding.PKCS1v15(),
                hashes.SHA256(),
            )

    async def test_session_survives_restart_then_expires(self):
        await self.client.authenticate()
        restored = api.AuthState(**json.loads(json.dumps(asdict(self.auth))))
        client = api.PropaneDepotClient(self.session, EMAIL, PASSWORD, restored)
        await client.get_tanks()
        await client.get_tanks()
        self.assertEqual(len(self.logins), 1)
        restored.expires_at = 0
        await client.get_tanks()
        self.assertEqual(len(self.logins), 2)
        self.assertEqual(len(self.registrations), 1)
        self.assertEqual(restored.private_key, self.auth.private_key)
        self.assertNotEqual(restored.session_id, self.auth.session_id)

    async def test_server_expiry_retries_only_once(self):
        await self.client.authenticate()
        self.overrides[TANKS] = [{"logged_in": 0}]
        await self.client.get_tanks()
        self.assertEqual(len(self.logins), 2)
        self.overrides[USER_INFO] = [
            web.Response(status=401),
            {"error": "session_expired"},
        ]
        with self.assertRaises(api.PropaneDepotConnectionError):
            await self.client.get_tanks()
        self.assertEqual(len(self.logins), 3)
        self.assertEqual(len(self.registrations), 1)

    async def test_rejected_password_does_not_register_again(self):
        self.overrides["login"] = [{"success": 1, "logged_in": 0}]
        with self.assertRaises(api.PropaneDepotAuthError):
            await self.client.authenticate()
        await self.client.authenticate()
        self.assertEqual(len(self.registrations), 1)
        self.assertNotEqual(self.logins[0]["nonce"], self.logins[1]["nonce"])

    async def test_rejected_key_replaced_once_after_expiry(self):
        await self.client.authenticate()
        self.auth.expires_at = 0
        original = self.auth.private_key
        self.overrides["login"] = [{"bad_sig": 1, "logged_in": 0}]
        await self.client.get_tanks()
        replacement = self.auth.private_key
        self.assertNotEqual(replacement, original)
        self.assertEqual(len(self.registrations), 2)
        self.auth.expires_at = 0
        await self.client.get_tanks()
        self.assertEqual(self.auth.private_key, replacement)
        self.assertEqual(len(self.registrations), 2)
        self.overrides["login"] = [{"bad_sig": 1}, {"bad_sig": 1}]
        with self.assertRaises(api.PropaneDepotConnectionError):
            await self.client.authenticate()
        self.assertEqual(len(self.registrations), 3)

    async def test_clock_and_network_failures_do_not_rotate_keys(self):
        await self.client.authenticate()
        self.overrides["login"] = [
            {"ts_expired": 1, "bad_sig": 1},
            web.Response(status=503),
        ]
        for _ in range(2):
            with self.assertRaises(api.PropaneDepotConnectionError):
                await self.client.authenticate()
        self.assertEqual(len(self.registrations), 1)

    async def test_incomplete_registration_preserves_device_and_key(self):
        self.overrides["LOG_DEVICE"] = [
            web.Response(status=503),
            {"key_registered_id": 7},
        ]
        for _ in range(2):
            with self.assertRaises(api.PropaneDepotConnectionError):
                await self.client.authenticate()
        await self.client.authenticate()
        first, retry, complete = self.registrations
        self.assertEqual(first["pub"], retry["pub"])
        self.assertEqual(first["info"], complete["info"])
        self.assertNotIn("registerKey", complete)
        self.assertEqual(complete["pubkey_id"], "7")

    async def test_invalid_login_responses(self):
        for response in (
            {},
            {"logged_in": 1, "session_id": "missing-cookie"},
            web.Response(status=302),
            web.Response(text="maintenance"),
        ):
            self.overrides["login"] = [response]
            with self.assertRaises(api.PropaneDepotConnectionError):
                await self.client.authenticate()
            self.assertFalse(self.auth.session_valid)
        self.assertEqual(len(self.registrations), 1)

    async def test_transient_failures_preserve_session(self):
        await self.client.authenticate()
        for endpoint, response in (
            (USER_INFO, web.Response(status=429)),
            (TANKS, web.Response(status=503)),
            (USER_INFO, {}),
            (TANKS, {"tanks": []}),
            (TANKS, {"tanks": [{}]}),
            (TANKS, web.Response(text="maintenance")),
            (USER_INFO, []),
        ):
            self.overrides[endpoint] = [response]
            with self.assertRaises(api.PropaneDepotConnectionError):
                await self.client.get_tanks()
        await self.client.get_tanks()
        self.assertEqual(len(self.logins), 1)
        self.assertEqual(len(self.registrations), 1)

    async def test_account_scoped_details_and_missing_values(self):
        self.accounts["200"] = {
            "setUpDisplayField": [
                {
                    "tank_number": "456",
                    "percent_in_tank": "0",
                    "tank_size": "500",
                    "last_delivery_date": "bad",
                },
                {
                    "tank_number": "789",
                    "quantity_in_tank": "0",
                    "last_delivery_quantity": "0",
                },
            ]
        }
        self.tanks["200"] = [
            {"tank_number": 789, "nickname": "Garage", "price": 0},
            {"tank_number": "456", "todayprice": "2.950"},
            {"tank_number": "101", "tank_capacity": "300"},
        ]
        tanks = await self.client.get_tanks()
        self.assertEqual(
            tanks[1:],
            [
                api.TankData(
                    "789",
                    "Garage",
                    current_gallons=0,
                    price_per_gallon=0,
                    last_delivery_gallons=0,
                ),
                api.TankData(
                    "456",
                    capacity_gallons=500,
                    fill_percentage=0,
                    price_per_gallon=2.95,
                ),
                api.TankData("101", capacity_gallons=300),
            ],
        )

    async def test_unavailable_reading_is_not_an_empty_tank(self):
        self.overrides[TANKS] = [
            {
                "skip_price": True,
                "tanks": [
                    {
                        "tank_number": "123",
                        "has_current_level": False,
                        "current_level": 0,
                        "price": 0,
                    },
                    {
                        "tank_number": "456",
                        "has_current_level": True,
                        "current_level": 0,
                    },
                ],
            }
        ]
        unavailable, empty = await self.client.get_tanks()
        self.assertIsNone(unavailable.current_gallons)
        self.assertIsNone(unavailable.fill_percentage)
        self.assertIsNone(unavailable.price_per_gallon)
        self.assertEqual(empty.current_gallons, 0)

    async def test_partial_and_invalid_fields(self):
        self.accounts["100"]["setUpDisplayField"][0].update(
            percent_in_tank="100.00000000000000001", last_delivery_quantity="350 liters"
        )
        self.tanks["100"][0].update(
            current_level="NaN", price="1,23", tank_capacity="-1"
        )
        with self.assertRaisesRegex(api.PropaneDepotConnectionError, "readable fill"):
            await self.client.get_tanks()
        self.tanks["100"][0]["current_level"] = 0
        self.assertEqual(
            await self.client.get_tanks(),
            [
                api.TankData(
                    "123",
                    "Test Tank",
                    current_gallons=0,
                    last_delivery_date=date(2026, 7, 23),
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
