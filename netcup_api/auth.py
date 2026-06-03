"""OAuth2 device-code authentication against netcup's Keycloak realm.

Security model (matches the official docs and the community ``netcup-cli``):
only the long-lived *offline refresh token* is persisted to disk (0600). The
short-lived access token (300s) is cached separately and silently refreshed.
"""

from __future__ import annotations

import json
import os
import time
import webbrowser
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from . import config


class AuthError(RuntimeError):
    """Raised for any authentication / token failure."""


@dataclass
class DeviceCode:
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_in: int
    interval: int


def _absolutize(uri: str | None, fallback: str) -> str:
    """Turn a possibly-relative verification URI into an absolute URL."""
    if not uri:
        return fallback
    if uri.startswith("http://") or uri.startswith("https://"):
        return uri
    return config.BASE_HOST.rstrip("/") + "/" + uri.lstrip("/")


def _write_secure(path, data: dict[str, Any]) -> None:
    config.ensure_config_dir()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _read_json(path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


class TokenManager:
    """Manages the device-flow login, token cache, refresh and revoke."""

    def __init__(self, timeout: float = 30.0) -> None:
        self._timeout = timeout

    # -- persistence --------------------------------------------------------
    @property
    def _creds(self) -> dict[str, Any]:
        return _read_json(config.CREDENTIALS_FILE)

    def _save_creds(self, **updates: Any) -> None:
        data = self._creds
        data.update({k: v for k, v in updates.items() if v is not None})
        _write_secure(config.CREDENTIALS_FILE, data)

    @property
    def refresh_token(self) -> str | None:
        return self._creds.get("refresh_token")

    @property
    def user_id(self) -> str | None:
        return self._creds.get("user_id")

    def is_authenticated(self) -> bool:
        return bool(self.refresh_token)

    # -- device flow --------------------------------------------------------
    def start_device_flow(self) -> DeviceCode:
        with httpx.Client(timeout=self._timeout) as c:
            r = c.post(
                config.DEVICE_AUTH_URL,
                data={"client_id": config.CLIENT_ID, "scope": config.SCOPE},
            )
        if r.status_code != 200:
            raise AuthError(f"device auth failed: HTTP {r.status_code}: {r.text}")
        d = r.json()
        user_code = d["user_code"]
        # Keycloak may return *relative* verification URIs (e.g. "/realms/scp/device").
        # Normalize them to absolute URLs so they are usable in a browser.
        verify = _absolutize(d.get("verification_uri"), config.DEVICE_VERIFICATION_URL)
        verify_complete = _absolutize(d.get("verification_uri_complete"), "")
        if not verify_complete:
            sep = "&" if "?" in verify else "?"
            verify_complete = f"{verify}{sep}user_code={user_code}"
        return DeviceCode(
            device_code=d["device_code"],
            user_code=user_code,
            verification_uri=verify,
            verification_uri_complete=verify_complete,
            expires_in=int(d.get("expires_in", 600)),
            interval=int(d.get("interval", 5)),
        )

    def poll_for_token(
        self, dc: DeviceCode, on_pending: Callable[[], None] | None = None
    ) -> dict[str, Any]:
        deadline = time.monotonic() + dc.expires_in
        interval = dc.interval
        with httpx.Client(timeout=self._timeout) as c:
            while time.monotonic() < deadline:
                r = c.post(
                    config.TOKEN_URL,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "device_code": dc.device_code,
                        "client_id": config.CLIENT_ID,
                    },
                )
                if r.status_code == 200:
                    tok = r.json()
                    self._store_token_response(tok)
                    return tok
                err = (r.json() or {}).get("error", "") if r.content else ""
                if err == "authorization_pending":
                    if on_pending:
                        on_pending()
                elif err == "slow_down":
                    interval += 5
                else:
                    raise AuthError(f"token polling failed: {err or r.text}")
                time.sleep(interval)
        raise AuthError("device code expired before authorization")

    def login(self, open_browser: bool = True, printer: Callable[[str], None] = print) -> dict:
        dc = self.start_device_flow()
        printer(
            "Open this URL in your browser and approve access:\n\n"
            f"    {dc.verification_uri_complete}\n\n"
            "If the code is not pre-filled, go to:\n\n"
            f"    {dc.verification_uri}\n\n"
            f"and enter this code: {dc.user_code}\n"
        )
        if open_browser:
            try:
                webbrowser.open(dc.verification_uri_complete)
            except Exception:  # noqa: BLE001 - headless is fine
                pass
        printer("Waiting for authorization...")
        tok = self.poll_for_token(dc)
        # Resolve and cache the SCP userId for /users/{userId}/... endpoints.
        try:
            self.fetch_user_id(force=True)
        except Exception:  # noqa: BLE001
            pass
        return tok

    # -- token cache & refresh ---------------------------------------------
    def _store_token_response(self, tok: dict[str, Any]) -> None:
        # Keycloak may rotate the refresh token; always keep the newest.
        if tok.get("refresh_token"):
            self._save_creds(refresh_token=tok["refresh_token"])
        access = tok.get("access_token")
        if access:
            expires_at = time.time() + int(tok.get("expires_in", config.ACCESS_TOKEN_TTL))
            _write_secure(
                config.TOKEN_CACHE_FILE,
                {"access_token": access, "expires_at": expires_at},
            )

    def _cached_access_token(self) -> str | None:
        cache = _read_json(config.TOKEN_CACHE_FILE)
        if cache.get("access_token") and cache.get("expires_at", 0) > time.time() + 30:
            return cache["access_token"]
        return None

    def refresh(self) -> str:
        rt = self.refresh_token
        if not rt:
            raise AuthError("not logged in — run `netcup auth login` first")
        with httpx.Client(timeout=self._timeout) as c:
            r = c.post(
                config.TOKEN_URL,
                data={
                    "client_id": config.CLIENT_ID,
                    "grant_type": "refresh_token",
                    "refresh_token": rt,
                },
            )
        if r.status_code != 200:
            raise AuthError(
                f"refresh failed (HTTP {r.status_code}). The offline token may have "
                f"expired (unused >{config.REFRESH_IDLE_DAYS}d). Re-run `netcup auth login`.\n{r.text}"
            )
        tok = r.json()
        self._store_token_response(tok)
        return tok["access_token"]

    def access_token(self, force_refresh: bool = False) -> str:
        if not force_refresh:
            cached = self._cached_access_token()
            if cached:
                return cached
        return self.refresh()

    # -- user info ----------------------------------------------------------
    def userinfo(self) -> dict[str, Any]:
        with httpx.Client(timeout=self._timeout) as c:
            r = c.get(
                config.USERINFO_URL,
                headers={"Authorization": f"Bearer {self.access_token()}"},
            )
        if r.status_code != 200:
            raise AuthError(f"userinfo failed: HTTP {r.status_code}: {r.text}")
        return r.json()

    def fetch_user_id(self, force: bool = False) -> str:
        if not force and self.user_id:
            return self.user_id
        info = self.userinfo()
        uid = str(info.get("id") or info.get("sub") or "")
        if not uid:
            raise AuthError("could not determine userId from userinfo response")
        self._save_creds(user_id=uid)
        return uid

    # -- revoke / logout ----------------------------------------------------
    def revoke(self) -> None:
        rt = self.refresh_token
        if rt:
            try:
                with httpx.Client(timeout=self._timeout) as c:
                    c.post(
                        config.REVOKE_URL,
                        data={
                            "client_id": config.CLIENT_ID,
                            "token": rt,
                            "token_type_hint": "refresh_token",
                        },
                    )
            except Exception:  # noqa: BLE001 - best effort
                pass
        for path in (config.CREDENTIALS_FILE, config.TOKEN_CACHE_FILE):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
