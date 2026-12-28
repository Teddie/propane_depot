"""Check device persistence across real config flows and coordinator reloads."""

import pytest
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.propane_depot.const import BASE_URL, DOMAIN, SESSION_COOKIE

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("enable_custom_integrations"),
]

DATA = {"email": "owner@example.com", "password": "test-password"}


def mock_api(mock, *, rejected=False, unavailable=False):
    """Each endpoint supplies only the fields read by the integration."""
    mock.post(
        f"{BASE_URL}/app_connector_anon?is_app=1",
        json={"key_registered_id": 10, "device_id": 11},
    )
    response = mock.request(
        "post",
        f"{BASE_URL}/login?is_app=1",
        json={
            "logged_in": 0 if rejected else 1,
            "session_id": "new-session",
            "session_name": "store_session",
        },
        cookies={SESSION_COOKIE: "test-cookie"},
    )
    response.cookies[SESSION_COOKIE].__getitem__.return_value = "1200"
    mock.post(
        f"{BASE_URL}/app_connector?is_app=1",
        status=503 if unavailable else 200,
        json={
            "membership_info": {"membership_accounts": {"100": {}}},
            "tanks": [{"tank_number": "123", "current_level": "50"}],
        },
    )


def paths(mock):
    return [url.path for _, url, _, _ in mock.mock_calls]


async def test_setup_retry_first_poll_reload_and_renewal(hass, aioclient_mock):
    mock_api(aioclient_mock, rejected=True)
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data=DATA
    )
    assert form["errors"] == {"base": "invalid_auth"}
    assert paths(aioclient_mock) == ["/app_connector_anon", "/login"]

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(form["flow_id"], DATA)
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state == ConfigEntryState.LOADED
    assert paths(aioclient_mock) == ["/login", "/app_connector", "/app_connector"]
    device = entry.data["auth"]
    assert device["key_id"] == "10"
    assert device["device_id"] == "11"
    assert device["private_key"]
    assert device["cookie"] == "test-cookie"

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert paths(aioclient_mock) == ["/app_connector", "/app_connector"]
    assert entry.data["auth"] == device

    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "auth": {**device, "expires_at": 0}}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert paths(aioclient_mock)[2:] == ["/login", "/app_connector", "/app_connector"]
    assert entry.data["auth"]["private_key"] == device["private_key"]
    assert entry.data["auth"]["expires_at"] > 0


async def test_legacy_entry_keeps_registration_when_first_read_fails(
    hass, aioclient_mock
):
    mock_api(aioclient_mock, unavailable=True)
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id=DATA["email"])
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.SETUP_RETRY
    saved = entry.data["auth"]
    assert saved["private_key"] and saved["device_id"] == "11"
    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.LOADED
    assert entry.data["auth"] == saved
    assert paths(aioclient_mock) == ["/app_connector", "/app_connector"]
