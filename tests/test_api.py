"""Exercise the scraper against a local website without Home Assistant."""

from dataclasses import replace
from datetime import date
import importlib
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web

# Home Assistant's pytest harness blocks sockets by default. The standalone
# unittest suite only needs aiohttp and BeautifulSoup.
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

TANK_HTML = """
<div class="collapse">
  <input name="tank_gauge_current123" value="350">
  <input name="tank_gauge_max123" value="1000">
  <input name="tank_gauge_percent123" value="35">
  <dl>
    <dt>Tank Description</dt><dd>Test Tank</dd>
    <dt>Today's Price</dt><dd>$2.490</dd>
    <dt>Last Delivery</dt><dd><dl>
      <dt>Date</dt><dd>07/23/2026</dd>
      <dt>Amount</dt><dd>606.80 gallons</dd>
    </dl></dd>
  </dl>
</div>
"""
LOGIN_HTML = '<form><input name="password_check" type="password"></form>'


class ClientTests(unittest.IsolatedAsyncioTestCase):
    """Verify CSRF cookies, failed authentication, and response validation."""

    async def asyncSetUp(self):
        self.tanks_gets = 0
        self.login_gets = 0
        self.login_posts = 0
        self.include_token = True
        self.token_value = None
        self.login_destination = "/user-home"
        self.home_html = '<a href="/logout">Sign out</a>'
        self.tanks_html = TANK_HTML
        self.expire_session = False
        self.tanks_redirect = None
        self.error_at = None
        self.error_status = 503

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self.handle_request)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base_url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        for name, path in (("LOGIN_URL", "/login"), ("TANKS_URL", "/tanks")):
            patcher = patch.object(api, name, base_url + path)
            patcher.start()
            self.addCleanup(patcher.stop)

        # IP cookies are allowed only for this loopback test server.
        self.session = aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True),
            timeout=aiohttp.ClientTimeout(total=5),
        )
        self.addAsyncCleanup(self.session.close)
        self.client = api.PropaneDepotClient(
            self.session, "test@example.com", "test-password"
        )

    async def handle_request(self, request):
        if (request.method, request.path) == self.error_at:
            return web.Response(status=self.error_status)
        if request.path == "/login" and request.method == "GET":
            self.login_gets += 1
            token = f"token-{self.login_gets}"
            value = token if self.token_value is None else self.token_value
            html = LOGIN_HTML
            if self.include_token:
                html += f'<input name="csrf_token" value="{value}">'
            response = web.Response(text=html)
            response.set_cookie("login_session", token)
            return response
        if request.path == "/login" and request.method == "POST":
            self.login_posts += 1
            data = await request.post()
            token = f"token-{self.login_gets}"
            if (
                not self.login_gets
                or request.cookies.get("login_session") != token
                or data.get("csrf_token") != token
                or data.get("email_check") != "test@example.com"
                or data.get("password_check") != "test-password"
                or data.get("cmdLogin") != "Login"
            ):
                raise web.HTTPSeeOther("/logout")
            response = web.HTTPSeeOther(self.login_destination)
            response.set_cookie("authenticated", "yes")
            raise response
        if request.path == "/user-home":
            return web.Response(text=self.home_html)
        if request.path == "/tanks":
            self.tanks_gets += 1
            if self.expire_session or request.cookies.get("authenticated") != "yes":
                raise web.HTTPSeeOther("/login")
            if self.tanks_redirect:
                raise web.HTTPSeeOther(self.tanks_redirect)
            return web.Response(text=self.tanks_html)
        return web.Response(text="Logged out")

    async def test_csrf_login_and_all_tank_fields(self):
        tanks = await self.client.get_tanks()
        self.assertEqual(len(tanks), 1)
        self.assertEqual(
            tanks[0],
            api.TankData(
                tank_id="123",
                name="Test Tank",
                current_gallons=350,
                capacity_gallons=1000,
                fill_percentage=35,
                price_per_gallon=2.49,
                last_delivery_date=date(2026, 7, 23),
                last_delivery_gallons=606.8,
            ),
        )
        # Every poll must obtain a fresh token and its matching session cookie.
        self.assertEqual(await self.client.get_tanks(), tanks)
        self.assertEqual(self.login_gets, 2)
        self.assertEqual(self.login_posts, 2)
        self.assertEqual(self.tanks_gets, 2)

    async def test_login_can_redirect_directly_to_tanks(self):
        self.login_destination = "/tanks"
        self.assertEqual(len(await self.client.get_tanks()), 1)
        self.assertEqual(self.tanks_gets, 1)

    async def test_tanks_redirect_to_maintenance_is_fetched_once(self):
        self.login_destination = "/tanks"
        self.tanks_redirect = "/maintenance"
        with self.assertRaises(api.PropaneDepotConnectionError):
            await self.client.get_tanks()
        self.assertEqual(self.tanks_gets, 1)

    async def test_signed_in_navigation_validates_without_fetching_tanks(self):
        self.assertTrue(await self.client.authenticate())
        self.assertEqual(self.tanks_gets, 0)

    async def test_ambiguous_login_reuses_fallback_tanks_page(self):
        self.home_html = "<h1>Welcome</h1>"
        self.assertEqual(len(await self.client.get_tanks()), 1)
        self.assertEqual(self.tanks_gets, 1)
        self.tanks_html = '<a href="/logout">Log out</a>'
        self.assertTrue(await self.client.authenticate())

    async def test_maintenance_is_retryable_and_next_poll_recovers(self):
        self.home_html = self.tanks_html = "<h1>Maintenance</h1>"
        with self.assertRaises(api.PropaneDepotConnectionError):
            await self.client.authenticate()
        self.assertEqual(self.tanks_gets, 1)
        with self.assertRaises(api.PropaneDepotConnectionError):
            await self.client.get_tanks()
        self.assertEqual(self.tanks_gets, 2)
        self.tanks_html = TANK_HTML
        self.assertEqual((await self.client.get_tanks())[0].current_gallons, 350)
        self.assertEqual(self.tanks_gets, 3)

    async def test_wrong_password_is_rejected(self):
        client = api.PropaneDepotClient(self.session, "test@example.com", "wrong")
        with self.assertRaises(api.PropaneDepotAuthError):
            await client.authenticate()
        self.assertEqual(self.tanks_gets, 0)

    async def test_missing_or_empty_csrf_token(self):
        for include_token in (False, True):
            with self.subTest(include_token=include_token):
                self.include_token = include_token
                self.token_value = ""
                with self.assertRaisesRegex(api.PropaneDepotConnectionError, "CSRF"):
                    await self.client.authenticate()
        self.assertEqual(self.login_posts, 0)

    async def test_login_and_logout_redirects_are_auth_errors(self):
        for destination in ("/login", "/logout", "/logout/"):
            with self.subTest(destination=destination):
                self.login_destination = destination
                with self.assertRaises(api.PropaneDepotAuthError):
                    await self.client.authenticate()

    async def test_login_form_at_success_url_is_auth_error(self):
        for form in (LOGIN_HTML, '<form action="/login"><input type="password"></form>'):
            with self.subTest(form=form):
                self.home_html = form
                with self.assertRaises(api.PropaneDepotAuthError):
                    await self.client.authenticate()

    async def test_expired_session_on_tank_fetch_is_auth_error(self):
        self.expire_session = True
        with self.assertRaises(api.PropaneDepotAuthError):
            await self.client.get_tanks()

    async def test_login_form_at_tanks_url_is_auth_error(self):
        self.tanks_html = LOGIN_HTML
        with self.assertRaises(api.PropaneDepotAuthError):
            await self.client.get_tanks()

    async def test_empty_or_changed_tank_page_is_not_success(self):
        for html in ("", "<h1>No tanks</h1>", "<h1>Maintenance</h1>"):
            with self.subTest(html=html):
                self.tanks_html = html
                with self.assertRaisesRegex(
                    api.PropaneDepotConnectionError, "No tank gauge inputs"
                ):
                    await self.client.get_tanks()

    async def test_no_tank_has_a_readable_fill_level(self):
        self.tanks_html = """
            <input name="tank_gauge_current1" value="N/A">
            <input name="tank_gauge_max1" value="500">
            <input name="tank_gauge_percent1" value="">
            <input name="tank_gauge_current2" value="NaN">
            <input name="tank_gauge_percent2" value="Infinity">
        """
        with self.assertRaisesRegex(
            api.PropaneDepotConnectionError, "no tank had a readable fill level"
        ):
            await self.client.get_tanks()

    async def test_partial_tanks_preserve_zero_readings_and_optional_metadata(self):
        self.tanks_html = """
            <input name="tank_gauge_max1" value="500">
            <input name="tank_gauge_current2" value="0">
            <div class="collapse">
              <input name="tank_gauge_percent3" value="0">
              <dl><dt>Tank Description</dt><dd>Garage</dd></dl>
            </div>
        """
        with self.assertLogs(api.__name__, level="DEBUG") as logs:
            tanks = await self.client.get_tanks()
        self.assertEqual(tanks, [
            api.TankData(tank_id="1", capacity_gallons=500),
            api.TankData(tank_id="2", current_gallons=0),
            api.TankData(tank_id="3", fill_percentage=0, name="Garage"),
        ])
        self.assertTrue(any("price_per_gallon" in line for line in logs.output))

    async def test_either_fill_field_alone_is_sufficient(self):
        for field in ("current", "percent"):
            with self.subTest(field=field):
                self.tanks_html = f'<input name="tank_gauge_{field}1" value="0">'
                self.assertEqual(len(await self.client.get_tanks()), 1)

    async def test_missing_definitions_never_borrow_another_value(self):
        full = (await self.client.get_tanks())[0]
        other = TANK_HTML.replace("123", "456")
        cases = (
            ("<dd>Test Tank</dd>", "", {"name": None}),
            ("<dd>$2.490</dd>", "", {"price_per_gallon": None}),
            ("<dd>Test Tank</dd>", "<span></span><dd>Wrong</dd>", {"name": None}),
            ("<dd>07/23/2026</dd>", "", {"last_delivery_date": None}),
            ("<dd>606.80 gallons</dd>", "<dt>Balance</dt><dd>12</dd>",
             {"last_delivery_gallons": None}),
            ("Last Delivery</dt>", "Last Delivery</dt><dt>Next delivery</dt>",
             {"last_delivery_date": None, "last_delivery_gallons": None}),
            ("<dd>$2.490</dd>", "<!-- formatting -->  <dd>$2.490</dd>", {}),
        )
        for old, new, changes in cases:
            with self.subTest(old=old, new=new):
                self.tanks_html = TANK_HTML.replace(old, new) + other
                self.assertEqual(await self.client.get_tanks(), [
                    replace(full, **changes), replace(full, tank_id="456")
                ])
        self.tanks_html = """
            <div class="collapse"><input name="tank_gauge_current123" value="1">
            <dl><dt>Tank Description</dt></dl></div>
        """ + other
        self.assertEqual(await self.client.get_tanks(), [
            api.TankData(tank_id="123", current_gallons=1), replace(full, tank_id="456")
        ])

    async def test_complete_numeric_fields_and_units(self):
        full = (await self.client.get_tanks())[0]
        cases = {
            "current_gallons": ("350", {"-1": None, "1,234": 1234, "5 liters": None, "1.5e2": 150}),
            "capacity_gallons": ("1000", {"0": 0, "1,000.5": 1000.5, "-1": None}),
            "fill_percentage": ('value="35"', {
                'value="100"': 100, 'value="0%"': 0, 'value="100.01"': None,
                'value="-0.01"': None, 'value="50 gallons"': None,
                'value="100.00000000000000001"': None,
            }),
            "price_per_gallon": ("$2.490", {
                "$0.000": 0, "$1,234.567": 1234.567, "12,34": None, "-1": None,
                "$1 extra": None, "1$2": None, "$NaN": None, "Infinity": None,
                "9" * 310: None,
            }),
            "last_delivery_gallons": ("606.80 gallons", {
                "0": 0, "1 gallon": 1, "1,234.50 gallons": 1234.5, "35 gal": 35,
                "-50 gallons": None, "350 liters": None, "3,50 gallons": None,
                "350 gallons pending": None, "1.2.3": None, "inf": None,
            }),
        }
        for field, (original, samples) in cases.items():
            for sample, expected in samples.items():
                with self.subTest(field=field, sample=sample):
                    self.tanks_html = TANK_HTML.replace(original, sample)
                    self.assertEqual(await self.client.get_tanks(), [
                        replace(full, **{field: expected})
                    ])

    async def test_invalid_fill_readings_fail_only_if_all_tanks_are_unreadable(self):
        self.tanks_html = """
            <input name="tank_gauge_current1" value="1,23">
            <input name="tank_gauge_percent1" value="101">
            <input name="tank_gauge_max1" value="500">
            <input name="tank_gauge_current2" value="-1">
        """
        with self.assertRaises(api.PropaneDepotConnectionError):
            await self.client.get_tanks()
        self.tanks_html += '<input name="tank_gauge_percent2" value="0">'
        self.assertEqual(await self.client.get_tanks(), [
            api.TankData(tank_id="1", capacity_gallons=500),
            api.TankData(tank_id="2", fill_percentage=0),
        ])

    async def test_website_errors_are_retryable(self):
        for stage in (("GET", "/login"), ("POST", "/login"), ("GET", "/tanks")):
            for status in (429, 503):
                with self.subTest(stage=stage, status=status):
                    self.error_at = stage
                    self.error_status = status
                    with self.assertRaisesRegex(
                        api.PropaneDepotConnectionError, str(status)
                    ):
                        await self.client.get_tanks()

    async def test_http_auth_errors(self):
        for stage in (("POST", "/login"), ("GET", "/tanks")):
            for status in (401, 403):
                with self.subTest(stage=stage, status=status):
                    self.error_at = stage
                    self.error_status = status
                    with self.assertRaises(api.PropaneDepotAuthError):
                        await self.client.get_tanks()


if __name__ == "__main__":
    unittest.main()
