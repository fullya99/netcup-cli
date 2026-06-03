"""Central configuration for the netcup SCP REST API client.

All endpoints live on the single host ``www.servercontrolpanel.de`` (the
``www.`` is required — the bare host was explicitly refuted during research).
Authentication is Keycloak (realm ``scp``) using the OAuth2 device-code flow.
"""

from __future__ import annotations

import os
from pathlib import Path

# --- Hosts -----------------------------------------------------------------
BASE_HOST = os.environ.get("NETCUP_BASE_HOST", "https://www.servercontrolpanel.de")

# The OpenAPI spec declares the server as "/scp-core"; paths start with /api/...
API_BASE = f"{BASE_HOST}/scp-core"

# --- Keycloak / OIDC -------------------------------------------------------
REALM = os.environ.get("NETCUP_REALM", "scp")
OIDC_BASE = f"{BASE_HOST}/realms/{REALM}/protocol/openid-connect"
DEVICE_AUTH_URL = f"{OIDC_BASE}/auth/device"
TOKEN_URL = f"{OIDC_BASE}/token"
REVOKE_URL = f"{OIDC_BASE}/revoke"
USERINFO_URL = f"{OIDC_BASE}/userinfo"
DEVICE_VERIFICATION_URL = f"{BASE_HOST}/realms/{REALM}/device"
WELL_KNOWN_URL = f"{BASE_HOST}/realms/{REALM}/.well-known/openid-configuration"

CLIENT_ID = os.environ.get("NETCUP_CLIENT_ID", "scp")
SCOPE = os.environ.get("NETCUP_SCOPE", "offline_access openid")

# --- Token lifetimes (observed server-side defaults) -----------------------
ACCESS_TOKEN_TTL = 300          # seconds; access tokens are valid 300s
REFRESH_IDLE_DAYS = 30          # offline refresh token dies after 30d unused

# --- Local state -----------------------------------------------------------
CONFIG_DIR = Path(
    os.environ.get("NETCUP_CONFIG_DIR", Path.home() / ".config" / "netcup-api")
)
CREDENTIALS_FILE = CONFIG_DIR / "credentials.json"   # {refresh_token, user_id}
TOKEN_CACHE_FILE = CONFIG_DIR / "token_cache.json"   # {access_token, expires_at}

# Bundled OpenAPI spec; can be overridden / refreshed.
PACKAGE_DIR = Path(__file__).resolve().parent
BUNDLED_SPEC = PACKAGE_DIR / "openapi.json"
SPEC_OVERRIDE = os.environ.get("NETCUP_OPENAPI")  # explicit path, optional
CACHED_SPEC = CONFIG_DIR / "openapi.json"

OPENAPI_URL = f"{API_BASE}/api/v1/openapi"
PING_PATH = "/api/ping"


def ensure_config_dir() -> Path:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        CONFIG_DIR.chmod(0o700)
    except OSError:
        pass
    return CONFIG_DIR
