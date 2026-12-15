"""Constants and option defaults for the SEQTA Engage integration."""

from __future__ import annotations

from typing import Any

DOMAIN = "seqta_engage"

# ---- Options (Configure dialog) ---------------------------------------------
CONF_DAYS_AHEAD = "days_ahead"          # how far ahead to read the timetable
CONF_SCAN_INTERVAL = "scan_interval"    # hours between refreshes
CONF_SPORT_KEYWORDS = "sport_keywords"  # class names that mean sports uniform
CONF_SPORT_UNIFORM = "sport_uniform"    # wording for a sport day
CONF_NORMAL_UNIFORM = "normal_uniform"  # wording for any other school day
CONF_DAILY_SUMMARY = "daily_summary"    # all-day calendar event per school day
CONF_PERIOD_TIMES = "period_times"      # fixes for wrong period times
CONF_ONEDRIVE_ENTRY = "onedrive_entry"  # OneDrive account for report PDFs
CONF_REPORTS_FOLDER = "reports_folder"  # folder for them inside OneDrive
CONF_REPORTS_DIR = "reports_dir"        # folder (e.g. a NAS share) for report PDFs
CONF_FEEDBACK_DIR = "feedback_dir"      # folder for assignment feedback files
CONF_FEEDBACK_FOLDER = "feedback_folder"  # OneDrive folder for them ("" = off)
CONF_CALENDAR_FEED = "calendar_feed"    # private .ics link per child (feed.py)
CONF_FEED_TOKEN = "feed_token"          # its random key; not a form field
CONF_NEW_LINK = "new_link"              # form-only tick box: replace the key
CONF_ICLOUD_SYNC = "icloud_sync"        # write timetables into iCloud calendars
CONF_ICLOUD = "icloud"                  # {child id: {user, password, calendar}}
CONF_ICLOUD_USER = "icloud_user"        # form-only fields on the iCloud page
CONF_ICLOUD_PASSWORD = "icloud_password"
CONF_ICLOUD_CALENDAR = "icloud_calendar"

DEFAULT_OPTIONS: dict[str, Any] = {
    # Schools publish a term or semester at a time; SEQTA returns nothing for
    # terms not published yet, so a long window is harmless.
    CONF_DAYS_AHEAD: 120,
    CONF_SCAN_INTERVAL: 6,
    CONF_SPORT_KEYWORDS: "Physical Education, Phys Ed, PE, Sport, Sports",
    CONF_SPORT_UNIFORM: "Sports uniform",
    CONF_NORMAL_UNIFORM: "Normal uniform",
    CONF_DAILY_SUMMARY: True,
    CONF_PERIOD_TIMES: "",
    # No OneDrive account by default: reports are listed but not copied.
    CONF_ONEDRIVE_ENTRY: None,
    CONF_REPORTS_FOLDER: "School Reports",
    # No folder by default either. Example: /media/school_reports
    CONF_REPORTS_DIR: "",
    # Assignment feedback is not saved anywhere by default.
    CONF_FEEDBACK_DIR: "",
    CONF_FEEDBACK_FOLDER: "",
    # The calendar feed is off until turned on: it carries rooms and names.
    CONF_CALENDAR_FEED: False,
    CONF_ICLOUD_SYNC: False,
}

# Name of the calendar made in each child's iCloud. Not "School", which an
# older sync script may already use.
DEFAULT_ICLOUD_CALENDAR = "Timetable"

# Past days kept in the calendar, so last week is still visible.
PAST_DAYS = 7

# A reply that looks partial (see model.looks_partial) is ignored this many
# times in a row. After that it is believed: the timetable really changed.
PARTIAL_ACCEPT_AFTER = 3

# How often to check the chosen NAS folders are still there (Repairs warning).
FOLDER_CHECK_MINUTES = 10
