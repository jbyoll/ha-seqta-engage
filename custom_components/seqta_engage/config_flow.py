"""Config + options flow: school site, parent login, and display choices."""

from __future__ import annotations

import os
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
    CONF_CALENDAR_FEED,
    CONF_DAILY_SUMMARY,
    CONF_DAYS_AHEAD,
    CONF_FEEDBACK_DIR,
    CONF_FEED_TOKEN,
    CONF_FEEDBACK_FOLDER,
    CONF_ICLOUD,
    CONF_ICLOUD_CALENDAR,
    CONF_ICLOUD_PASSWORD,
    CONF_ICLOUD_SYNC,
    CONF_ICLOUD_USER,
    CONF_NEW_LINK,
    CONF_NORMAL_UNIFORM,
    CONF_ONEDRIVE_ENTRY,
    CONF_PERIOD_TIMES,
    CONF_REPORTS_DIR,
    CONF_REPORTS_FOLDER,
    CONF_SCAN_INTERVAL,
    CONF_SPORT_KEYWORDS,
    CONF_SPORT_UNIFORM,
    DEFAULT_ICLOUD_CALENDAR,
    DEFAULT_OPTIONS,
    DOMAIN,
)
from .cloudsync import CALENDAR, PASSWORD, USER, async_check_login
from .feed import base_url, feed_links, new_token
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


async def _check_reports_dir(hass: HomeAssistant, path: str) -> str | None:
    """Return an error key if HA may not or cannot write to ``path``."""
    if not os.path.isabs(path):
        return "reports_dir_not_allowed"
    # is_allowed_path resolves the path on disk, so it runs in a worker
    # thread: a slow or hung NAS mount must not stall the event loop.
    if not await hass.async_add_executor_job(hass.config.is_allowed_path, path):
        return "reports_dir_not_allowed"
    if await hass.async_add_executor_job(os.path.isdir, path):
        return None
    # A new subfolder of a folder that exists (say "reports" inside a NAS
    # share) is created now, while the share is known to be there. It is
    # never created later: a missing folder then means the NAS is offline.
    if not await hass.async_add_executor_job(os.path.isdir, os.path.dirname(path)):
        return "reports_dir_missing"
    try:
        await hass.async_add_executor_job(os.mkdir, path)
    except OSError:
        return "reports_dir_not_allowed"
    return None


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

    def __init__(self) -> None:
        self._options: dict[str, Any] = {}
        self._queue: dict[int, str] = {}  # children still to ask about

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
            # ...and a cleared folder: "" turns the folder copy off.
            folder = user_input.setdefault(CONF_REPORTS_DIR, "").strip()
            folder = folder.rstrip("/") or folder
            user_input[CONF_REPORTS_DIR] = folder
            # The same two fields again for assignment feedback.
            feedback = user_input.setdefault(CONF_FEEDBACK_DIR, "").strip()
            feedback = feedback.rstrip("/") or feedback
            user_input[CONF_FEEDBACK_DIR] = feedback
            user_input[CONF_FEEDBACK_FOLDER] = user_input.setdefault(
                CONF_FEEDBACK_FOLDER, ""
            ).strip()
            try:
                parse_period_times(user_input[CONF_PERIOD_TIMES])
            except ValueError:
                errors[CONF_PERIOD_TIMES] = "bad_period_times"
            if folder and (err := await _check_reports_dir(self.hass, folder)):
                errors[CONF_REPORTS_DIR] = err
            if feedback and (err := await _check_reports_dir(self.hass, feedback)):
                errors[CONF_FEEDBACK_DIR] = err
            # With errors, fall through and show the form again.
            if not errors:
                self._options = user_input
                if user_input[CONF_CALENDAR_FEED]:
                    # Keep the current key (links stay the same), or make one.
                    # Off, the key is dropped, so old links stop working.
                    user_input[CONF_FEED_TOKEN] = (
                        self.config_entry.options.get(CONF_FEED_TOKEN) or new_token()
                    )
                if user_input[CONF_ICLOUD_SYNC]:
                    # One page per child, then the links page.
                    self._queue = dict(self._children())
                    return await self.async_step_icloud()
                return await self._async_finish()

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
                # Optional copy of report PDFs to a folder, e.g. a NAS share
                # mounted under /media. Left empty = off.
                vol.Optional(
                    CONF_REPORTS_DIR,
                    description={"suggested_value": current[CONF_REPORTS_DIR]},
                ): str,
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
                # Assignment feedback: a folder, and/or a OneDrive folder
                # (which needs the OneDrive account above). Empty = off.
                vol.Optional(
                    CONF_FEEDBACK_DIR,
                    description={"suggested_value": current[CONF_FEEDBACK_DIR]},
                ): str,
                vol.Optional(
                    CONF_FEEDBACK_FOLDER,
                    description={"suggested_value": current[CONF_FEEDBACK_FOLDER]},
                ): str,
                # A private calendar link per child for Apple, Outlook or
                # Google (feed.py). The links are shown on the next page.
                vol.Required(
                    CONF_CALENDAR_FEED, default=current[CONF_CALENDAR_FEED]
                ): bool,
                # Write the timetable straight into each child's iCloud
                # (cloudsync.py). Their Apple Accounts are asked for next.
                vol.Required(
                    CONF_ICLOUD_SYNC, default=current[CONF_ICLOUD_SYNC]
                ): bool,
            }
        )
        # The links are shown here too once the feed is on, so they are easy
        # to find again.
        token = self.config_entry.options.get(CONF_FEED_TOKEN)
        links = feed_links(self.hass, token, self._children()) if token else {}
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "links": "Calendar links:\n"
                + "\n".join(f"- **{name}**: `{url}`" for name, url in links.items())
                if links
                else ""
            },
        )

    def _children(self) -> dict[int, str]:
        """Child id -> name, as last read from SEQTA (empty if not loaded)."""
        coordinator = getattr(self.config_entry, "runtime_data", None)
        data = (coordinator.data or {}) if coordinator else {}
        return {cid: child.name for cid, child in data.items()}

    async def _async_finish(self) -> ConfigFlowResult:
        """After the iCloud pages: show the links, or save."""
        if self._options[CONF_CALENDAR_FEED]:
            return await self.async_step_feed()
        return self.async_create_entry(data=self._options)

    async def async_step_icloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """One child's Apple Account, app-specific password and calendar name."""
        if not self._queue:
            return await self._async_finish()
        child_id, name = next(iter(self._queue.items()))
        saved = (self.config_entry.options.get(CONF_ICLOUD) or {}).get(str(child_id), {})
        errors: dict[str, str] = {}
        if user_input is not None:
            user = user_input.get(CONF_ICLOUD_USER, "").strip()
            # A blank password keeps the saved one (it is never shown again).
            # Apple shows them as xxxx-xxxx-xxxx-xxxx; spaces are dropped.
            password = (
                user_input.get(CONF_ICLOUD_PASSWORD, "").replace(" ", "")
                or saved.get(PASSWORD, "")
            )
            calendar = user_input[CONF_ICLOUD_CALENDAR].strip() or DEFAULT_ICLOUD_CALENDAR
            if user and not password:
                errors[CONF_ICLOUD_PASSWORD] = "icloud_password_needed"
            elif user and (err := await async_check_login(self.hass, user, password)):
                errors["base"] = err
            if not errors:
                # No Apple Account given: this child is not synced.
                accounts = self._options.setdefault(CONF_ICLOUD, {})
                if user:
                    accounts[str(child_id)] = {
                        USER: user,
                        PASSWORD: password,
                        CALENDAR: calendar,
                    }
                del self._queue[child_id]
                return await self.async_step_icloud()

        return self.async_show_form(
            step_id="icloud",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_ICLOUD_USER,
                        description={"suggested_value": saved.get(USER, "")},
                    ): str,
                    vol.Optional(CONF_ICLOUD_PASSWORD): _PASSWORD,
                    vol.Required(
                        CONF_ICLOUD_CALENDAR,
                        default=saved.get(CALENDAR, DEFAULT_ICLOUD_CALENDAR),
                    ): str,
                }
            ),
            description_placeholders={
                "child": name,
                "saved": " A password is saved: leave it empty to keep it."
                if saved.get(PASSWORD)
                else "",
            },
            errors=errors,
        )

    async def async_step_feed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show each child's calendar link; optionally replace them all."""
        if user_input is not None:
            if not user_input.get(CONF_NEW_LINK):
                return self.async_create_entry(data=self._options)
            # New key: every link changes and the old ones stop working.
            self._options[CONF_FEED_TOKEN] = new_token()

        links = feed_links(self.hass, self._options[CONF_FEED_TOKEN], self._children())
        _, from_anywhere = base_url(self.hass)
        return self.async_show_form(
            step_id="feed",
            data_schema=vol.Schema({vol.Optional(CONF_NEW_LINK, default=False): bool}),
            description_placeholders={
                "links": "\n".join(f"- **{name}**: `{url}`" for name, url in links.items())
                or "No children yet: the links appear here once SEQTA has been read.",
                "warning": ""
                if from_anywhere
                else "**These links only work on your home network.** Apple, "
                "Outlook and Google fetch the feed from the internet, so turn on "
                "Home Assistant Cloud remote access or set an external URL under "
                "Settings > System > Network first.",
            },
        )
