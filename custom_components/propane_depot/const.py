"""Constants for the Propane Depot integration."""

from datetime import timedelta

DOMAIN = "propane_depot"

LOGIN_URL = "https://myaccount.propanedepot.com/login"
TANKS_URL = "https://myaccount.propanedepot.com/tanks"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_DEBUG_MODE = "debug_mode"

DEFAULT_SCAN_INTERVAL = timedelta(hours=12)
DEFAULT_DEBUG_MODE = False
MIN_SCAN_INTERVAL_HOURS = 1
MAX_SCAN_INTERVAL_HOURS = 24

REQUEST_TIMEOUT = 30
