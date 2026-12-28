"""Exercise config flows, polling and entity identity through Home Assistant."""

from dataclasses import asdict
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.propane_depot.api import PropaneDepotConnectionError, TankData
from custom_components.propane_depot.auth import AuthState
from custom_components.propane_depot.const import DOMAIN

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("enable_custom_integrations"),
]

EMAIL = "Owner@example.com"
UID = EMAIL.lower()
DATA = {"email": EMAIL, "password": "old-password"}
KEYS = (
    "fill_level",
    "tank_capacity",
    "fill_percentage",
    "price_per_gallon",
    "last_delivery_date",
    "last_delivery_amount",
)


@pytest.fixture(autouse=True)
def fetch():
    with patch(
        "custom_components.propane_depot.api.PropaneDepotClient.get_tanks",
        return_value=[TankData("123", current_gallons=350)],
    ) as mock:
        yield mock


@pytest.fixture
def validate():
    with patch(
        "custom_components.propane_depot.config_flow._validate_credentials"
    ) as mock:
        yield mock


def add_entry(hass, *, uid=UID, email=EMAIL, **kwargs):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=uid,
        title=uid,
        data={**DATA, "email": email},
        **kwargs,
    )
    entry.add_to_hass(hass)
    return entry


def entities(hass, entry):
    registry_entries = er.async_entries_for_config_entry(
        er.async_get(hass), entry.entry_id
    )
    return {item.unique_id: item.entity_id for item in registry_entries}


async def setup(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.LOADED


@pytest.mark.parametrize("uid", [EMAIL.lower(), "legacy@example.com"])
async def test_duplicate_login_including_unreconciled_entry(hass, validate, uid):
    existing = add_entry(hass, uid=uid)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data={**DATA, "email": f" {EMAIL.upper()} "}
    )
    validate.assert_not_awaited()
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [existing]


async def test_different_account_has_separate_sensor_identity(hass, validate):
    first = add_entry(hass)
    await setup(hass, first)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={**DATA, "email": " Other@example.com "},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    second = result["result"]
    await hass.async_block_till_done()
    assert second.unique_id == "other@example.com"
    assert second.data["email"] == "Other@example.com"
    assert len(entities(hass, first)) == len(entities(hass, second)) == 6
    assert entities(hass, first).keys().isdisjoint(entities(hass, second))


@pytest.mark.parametrize("step", ["reconfigure", "reauth"])
async def test_password_only_reloads_once(hass, validate, step):
    entry = add_entry(hass)
    old = AuthState(
        private_key="stored-key", key_id="12", device_id="34", session_id="old"
    )
    hass.config_entries.async_update_entry(entry, data={**DATA, "auth": asdict(old)})
    await setup(hass, entry)

    async def sign_in(hass, email, password, auth):
        assert auth == old
        auth.session_id = "renewed"

    validate.side_effect = sign_in
    if step == "reconfigure":
        form = await entry.start_reconfigure_flow(hass)
    else:
        form = await entry.start_reauth_flow(hass)
    assert set(form["data_schema"].schema) == {"password"}
    assert form["description_placeholders"]["email"] == EMAIL
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], {"password": "new-password"}
        )
        await hass.async_block_till_done()
        reload_entry.assert_awaited_once_with(entry.entry_id)
    old.session_id = "renewed"
    validate.assert_awaited_once_with(hass, EMAIL, "new-password", old)
    assert result["reason"] == f"{step}_successful"
    assert entry.data == {**DATA, "password": "new-password", "auth": asdict(old)}


@pytest.mark.parametrize(
    ("options", "hours", "debug", "reloads"),
    [
        ({}, 3, False, 1),
        ({}, 12, True, 1),
        ({}, 12, False, 0),
        ({"scan_interval": 5, "debug_mode": True}, 5, True, 0),
    ],
)
async def test_option_reloads(hass, options, hours, debug, reloads):
    entry = add_entry(hass, options=options)
    await setup(hass, entry)
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        manager = hass.config_entries.options
        form = await manager.async_init(entry.entry_id)
        result = await manager.async_configure(
            form["flow_id"], {"scan_interval": hours, "debug_mode": debug}
        )
        await hass.async_block_till_done()
        assert reload_entry.await_count == reloads
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.update_interval.total_seconds() == hours * 3600
    assert entry.options.get("debug_mode", False) == debug


async def test_upgrade_reuses_registered_sensor_ids(hass):
    entry = add_entry(hass, uid="old@example.com")
    registry = er.async_get(hass)
    before = {}
    for key in KEYS:
        uid = f"{entry.entry_id}_123_{key}"
        before[uid] = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            uid,
            config_entry=entry,
            suggested_object_id=f"existing_{key}",
        ).entity_id
    await setup(hass, entry)
    assert entry.unique_id == EMAIL.lower()
    assert entry.title == EMAIL
    assert entities(hass, entry) == before


async def test_conflicting_upgrade_preserves_both_entries(hass, fetch):
    owner = add_entry(hass)
    await setup(hass, owner)
    legacy = add_entry(hass, uid="old@example.com")
    er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, f"{legacy.entry_id}_123_fill_level", config_entry=legacy
    )
    before = [entities(hass, e) for e in (owner, legacy)]
    fetch.reset_mock()
    assert not await hass.config_entries.async_setup(legacy.entry_id)
    assert legacy.state == ConfigEntryState.SETUP_ERROR
    assert legacy.error_reason_translation_key == "account_conflict"
    assert legacy.error_reason_translation_placeholders["email"] == EMAIL
    assert legacy.unique_id == legacy.title == "old@example.com"
    assert owner.state == ConfigEntryState.LOADED
    assert owner.unique_id == EMAIL.lower()
    assert [entities(hass, e) for e in (owner, legacy)] == before
    fetch.assert_not_awaited()


async def test_discovery_disappearance_and_recovery(hass, fetch):
    entry = add_entry(hass)
    await setup(hass, entry)
    first = entities(hass, entry)
    assert len(first) == 6
    coordinator = entry.runtime_data

    async def poll(tanks):
        fetch.return_value = tanks
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    both = [TankData("123", current_gallons=300), TankData("456", fill_percentage=0)]
    await poll(both)
    registered = entities(hass, entry)
    assert len(registered) == 12
    assert first.items() <= registered.items()
    price = registered[f"{entry.entry_id}_456_price_per_gallon"]
    percentage = registered[f"{entry.entry_id}_456_fill_percentage"]
    assert hass.states.get(price).state == STATE_UNKNOWN

    await poll(both[1:])
    assert all(
        hass.states.get(eid).state == STATE_UNAVAILABLE for eid in first.values()
    )
    assert float(hass.states.get(percentage).state) == 0

    fetch.side_effect = PropaneDepotConnectionError("no readable fill level")
    await coordinator.async_refresh()
    assert all(
        hass.states.get(eid).state == STATE_UNAVAILABLE for eid in registered.values()
    )

    fetch.side_effect = None
    await poll(both)
    assert entities(hass, entry) == registered
    assert (
        float(hass.states.get(first[f"{entry.entry_id}_123_fill_level"]).state) == 300
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    coordinator.async_set_updated_data({"789": TankData("789", current_gallons=1)})
    await hass.async_block_till_done()
    assert entities(hass, entry) == registered
