"""Exercise the scraper against a local website without Home Assistant."""

from datetime import date
import importlib
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web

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
        self.login_gets = 0
        self.login_posts = 0
        self.include_token = True
        self.token_value = None
        self.login_destination = "/user-home"
        self.home_html = "<h1>Account</h1>"
        self.tanks_html = TANK_HTML
        self.expire_session = False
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
            if self.expire_session or request.cookies.get("authenticated") != "yes":
                raise web.HTTPSeeOther("/login")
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

    async def test_login_can_redirect_directly_to_tanks(self):
        self.login_destination = "/tanks"
        self.assertEqual(len(await self.client.get_tanks()), 1)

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
        self.home_html = LOGIN_HTML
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
