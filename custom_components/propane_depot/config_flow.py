"""Config flow for Propane Depot integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from . import account_id, find_account_entry
from .api import PropaneDepotAuthError, PropaneDepotClient, PropaneDepotConnectionError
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
    MAX_SCAN_INTERVAL_HOURS,
    MIN_SCAN_INTERVAL_HOURS,
)
from .coordinator import create_session


async def _validate_credentials(
    hass: HomeAssistant, email: str, password: str, auth: AuthState
) -> None:
    """Sign in with the submitted password, retaining registration on retries."""
    session = create_session(hass, auto_cleanup=False)
    try:
        await PropaneDepotClient(session, email, password, auth).authenticate()
    finally:
        session.detach()


class PropaneDepotConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Propane Depot."""

    VERSION = 1
    _auth: AuthState | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial setup step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]

            unique_id = account_id(email)
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()
            if find_account_entry(self.hass, unique_id):
                return self.async_abort(reason="already_configured")
            if self._auth is None:
                self._auth = AuthState()
            try:
                await _validate_credentials(self.hass, email, password, self._auth)
            except PropaneDepotAuthError:
                errors["base"] = "invalid_auth"
            except PropaneDepotConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=email,
                    data={
                        CONF_EMAIL: email,
                        CONF_PASSWORD: password,
                        CONF_AUTH: asdict(self._auth),
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle reauthentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reauth confirmation with new password."""
        return await self._async_password_step(
            "reauth_confirm", self._get_reauth_entry(), user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update the password for the configured account."""
        return await self._async_password_step(
            "reconfigure", self._get_reconfigure_entry(), user_input
        )

    async def _async_password_step(
        self, step_id: str, entry: ConfigEntry, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        email = entry.data[CONF_EMAIL].strip()
        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            if self._auth is None:
                self._auth = AuthState(**entry.data.get(CONF_AUTH, {}))
            try:
                await _validate_credentials(self.hass, email, password, self._auth)
            except PropaneDepotAuthError:
                errors["base"] = "invalid_auth"
            except PropaneDepotConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_PASSWORD: password,
                        CONF_AUTH: asdict(self._auth),
                    },
                    reload_even_if_entry_is_unchanged=step_id == "reauth_confirm",
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={"email": email},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> PropaneDepotOptionsFlow:
        """Get the options flow handler."""
        return PropaneDepotOptionsFlow()


class PropaneDepotOptionsFlow(OptionsFlowWithReload):
    """Handle options for Propane Depot."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage integration options."""
        current_hours = self.config_entry.options.get(
            CONF_SCAN_INTERVAL,
            int(DEFAULT_SCAN_INTERVAL.total_seconds() / 3600),
        )
        current_debug = self.config_entry.options.get(
            CONF_DEBUG_MODE, DEFAULT_DEBUG_MODE
        )

        if user_input is not None:
            if user_input == {
                CONF_SCAN_INTERVAL: current_hours,
                CONF_DEBUG_MODE: current_debug,
            }:
                # Keep implicit defaults so saving them does not trigger a reload.
                return self.async_create_entry(data=dict(self.config_entry.options))
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=current_hours,
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL_HOURS,
                            max=MAX_SCAN_INTERVAL_HOURS,
                            step=1,
                            unit_of_measurement="hours",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_DEBUG_MODE,
                        default=current_debug,
                    ): BooleanSelector(),
                }
            ),
        )
