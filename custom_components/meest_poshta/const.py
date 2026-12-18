"""Constants for the Meest integration."""

from datetime import timedelta

DOMAIN = "meest_poshta"

CONF_REFRESH_TOKEN = "refresh_token"
CONF_BRANCHES = "branches"
CONF_ENGLISH = "english"

UPDATE_INTERVAL = timedelta(minutes=15)
# Keep the last known parcels through outages up to this long
STALE_AFTER = timedelta(days=1)

LOGIN_URL = "https://24.meest.com/uk/my-parcels"
# Where the browser lists the cookie
COOKIE_SITE = "https://24.meest.com"

EVENT_PARCEL_STATUS = f"{DOMAIN}_parcel_status"
