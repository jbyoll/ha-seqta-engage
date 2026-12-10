"""Config + options flow: school site, parent login, and display choices."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import (
    SeqtaAuthError,
    SeqtaClient,
    SeqtaError,
    SeqtaPasswordLoginDisabled,
    normalise_url,
)
from .const import (
    CONF_DAILY_SUMMARY,
    CONF_DAYS_AHEAD,
    CONF_NORMAL_UNIFORM,
    CONF_ONEDRIVE_ENTRY,
    CONF_PERIOD_TIMES,
    CONF_REPORTS_FOLDER,
    CONF_SCAN_INTERVAL,
    CONF_SPORT_KEYWORDS,
    CONF_SPORT_UNIFORM,
    DEFAULT_OPTIONS,
    DOMAIN,
)
from .model import parse_period_times

_PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


async def _try_login(hass: HomeAssistant, url: str, username: str, password: str) -> str | None:
    """Sign in and list the children. Returns an error key, or None when OK."""
    # Own cookie jar: the sign-in lives in a session cookie.
    session = async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar())
    client = SeqtaClient(session, url, username, password)
    try:
        children = await client.children()
    except SeqtaPasswordLoginDisabled:
        return "password_login_disabled"
    except SeqtaAuthError:
        return "invalid_auth"
    except (SeqtaError, KeyError, TypeError):
        return "cannot_connect"
    return None if children else "no_children"


def _whole_number(low: int, high: int, unit: str) -> vol.All:
    """A whole number typed into a box."""
    return vol.All(
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=low,
                max=high,
                step=1,
                mode=selector.NumberSelectorMode.BOX,
                unit_of_measurement=unit,
            )
        ),
        vol.Coerce(int),
    )


class SeqtaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a parent login for one school."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            try:
                url = normalise_url(user_input[CONF_URL])
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            else:
                # One entry per login per school.
                host = urlsplit(url).netloc
                await self.async_set_unique_id(f"{host}|{username.lower()}")
                self._abort_if_unique_id_configured()
                error = await _try_login(
                    self.hass, url, username, user_input[CONF_PASSWORD]
                )
                if error:
                    errors["base"] = error
                else:
                    return self.async_create_entry(
                        title=host,
                        data={
                            CONF_URL: url,
                            CONF_USERNAME: username,
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                        },
                    )

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_URL, default=defaults.get(CONF_URL, vol.UNDEFINED)): str,
                vol.Required(
                    CONF_USERNAME, default=defaults.get(CONF_USERNAME, vol.UNDEFINED)
                ): str,
                # Never pre-filled, even after an error.
                vol.Required(CONF_PASSWORD): _PASSWORD,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """SEQTA refused the saved password: ask for a new one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await _try_login(
                self.hass,
                entry.data[CONF_URL],
                entry.data[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SeqtaOptionsFlow()


class SeqtaOptionsFlow(OptionsFlow):
    """Change how far ahead to read, uniform wording and period-time fixes."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            # A cleared text box is left out of the form data; store "" so it
            # replaces the old value.
            user_input.setdefault(CONF_PERIOD_TIMES, "")
            user_input.setdefault(CONF_SPORT_KEYWORDS, "")
            # Same for a cleared OneDrive account: None turns the copy off.
            user_input.setdefault(CONF_ONEDRIVE_ENTRY, None)
            try:
                parse_period_times(user_input[CONF_PERIOD_TIMES])
            except ValueError:
                errors[CONF_PERIOD_TIMES] = "bad_period_times"
            else:
                return self.async_create_entry(data=user_input)

        current = user_input or {**DEFAULT_OPTIONS, **self.config_entry.options}
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_DAYS_AHEAD, default=current[CONF_DAYS_AHEAD]
                ): _whole_number(7, 365, "days"),
                vol.Required(
                    CONF_SCAN_INTERVAL, default=current[CONF_SCAN_INTERVAL]
                ): _whole_number(1, 24, "hours"),
                # Optional text boxes use suggested_value so they can be emptied.
                vol.Optional(
                    CONF_SPORT_KEYWORDS,
                    description={"suggested_value": current[CONF_SPORT_KEYWORDS]},
                ): str,
                vol.Required(
                    CONF_SPORT_UNIFORM, default=current[CONF_SPORT_UNIFORM]
                ): str,
                vol.Required(
                    CONF_NORMAL_UNIFORM, default=current[CONF_NORMAL_UNIFORM]
                ): str,
                vol.Required(
                    CONF_DAILY_SUMMARY, default=current[CONF_DAILY_SUMMARY]
                ): bool,
                vol.Optional(
                    CONF_PERIOD_TIMES,
                    description={"suggested_value": current[CONF_PERIOD_TIMES]},
                ): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
                # Optional copy of report PDFs through HA's OneDrive
                # integration. Left empty = off.
                vol.Optional(
                    CONF_ONEDRIVE_ENTRY,
                    description={"suggested_value": current[CONF_ONEDRIVE_ENTRY]},
                ): selector.ConfigEntrySelector(
                    selector.ConfigEntrySelectorConfig(integration="onedrive")
                ),
                vol.Required(
                    CONF_REPORTS_FOLDER, default=current[CONF_REPORTS_FOLDER]
                ): str,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
