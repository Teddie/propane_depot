"""Constants for the Propane Depot integration."""

from datetime import timedelta

DOMAIN = "propane_depot"

BASE_URL = "https://myaccount.propanedepot.com"
# App-wide identifiers shipped in the Android app's app_config.json.
APP_VERSION = "3.0.11"
BUILD_NUMBER = "10100340"
APP_TOKEN = "GLvcgOIpVE"
BUILD_TOKEN = "Z9KxZjpbQiaQYhL5"
SESSION_COOKIE = "store_session_credit_cookie"

CONF_AUTH = "auth"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_DEBUG_MODE = "debug_mode"

DEFAULT_SCAN_INTERVAL = timedelta(hours=12)
DEFAULT_DEBUG_MODE = False
MIN_SCAN_INTERVAL_HOURS = 1
MAX_SCAN_INTERVAL_HOURS = 24

REQUEST_TIMEOUT = 30
