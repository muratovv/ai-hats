"""Exchange an expired grok access token before the process starts."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

from ai_hats_core.atomic_io import atomic_write_bytes
from filelock import FileLock, Timeout

logger = logging.getLogger(__name__)

_TIMEOUT_S = 15
_LOCK_TIMEOUT_S = 30
_BODY_CAP = 65536


class AuthRefreshRefused(RuntimeError):
    """The identity provider rejected the refresh, or the exchange did not finish."""


def refresh_expired_auth(
    home: Path,
    post: Callable[[str, Mapping[str, str]], Mapping[str, object]],
    *,
    now: datetime,
    discover: Callable[[str], Mapping[str, object]],
) -> bool:
    """Write a new access token when the persistent file is already expired."""
    auth = _persistent_auth(home)
    if auth is None:
        return False
    lock_path = auth.parent / ".ai-hats" / "auth.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Held across the POST so the next launch reads the new expiry.
        with FileLock(str(lock_path), timeout=_LOCK_TIMEOUT_S):
            return _exchange(auth, post, now=now, discover=discover)
    except Timeout as exc:
        raise AuthRefreshRefused("grok token refresh did not finish") from exc


def discover_document(url: str, *, opener=None) -> Mapping[str, object]:
    """GET an OIDC discovery document. No retry."""
    return _https_json(url, data=None, headers={"Accept": "application/json"}, opener=opener)


def post_form(url: str, form: Mapping[str, str], *, opener=None) -> Mapping[str, object]:
    """POST a form body once. An error document comes back as the mapping."""
    data = urllib.parse.urlencode(form).encode("utf-8")
    return _https_json(
        url,
        data=data,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        opener=opener,
    )


def _persistent_auth(home: Path) -> Path | None:
    auth = home / "auth.json"
    if auth.is_symlink():
        target = auth.resolve()  # replace() on the link would swap the symlink for a file
    elif auth.is_file():
        target = auth
    else:
        return None
    if not target.is_file():
        return None
    return target


def _exchange(
    auth: Path,
    post: Callable[[str, Mapping[str, str]], Mapping[str, object]],
    *,
    now: datetime,
    discover: Callable[[str], Mapping[str, object]],
) -> bool:
    try:
        raw = auth.read_bytes()
    except OSError:
        return False
    try:
        document = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    found = _credential(document)
    if found is None:
        return False
    name, record = found
    if not _needs_refresh(record, now):
        return False
    issuer = record.get("oidc_issuer")
    client_id = record.get("oidc_client_id")
    refresh = record.get("refresh_token")
    if (
        not isinstance(issuer, str)
        or not issuer.startswith("https://")
        or not isinstance(client_id, str)
        or not client_id
        or not isinstance(refresh, str)
        or not refresh
    ):
        return False
    try:
        discovered = discover(issuer.rstrip("/") + "/.well-known/openid-configuration")
    except AuthRefreshRefused:
        raise
    except (TimeoutError, OSError, urllib.error.URLError) as exc:
        raise AuthRefreshRefused("grok token refresh did not finish") from exc
    endpoint = discovered.get("token_endpoint") if isinstance(discovered, Mapping) else None
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        raise AuthRefreshRefused("grok token refresh did not finish")
    try:
        body = post(
            endpoint,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
            },
        )
    except AuthRefreshRefused:
        raise
    except (TimeoutError, OSError, urllib.error.URLError) as exc:
        raise AuthRefreshRefused("grok token refresh did not finish") from exc
    if not isinstance(body, Mapping):
        raise AuthRefreshRefused("grok token refresh did not finish")
    error = body.get("error")
    if isinstance(error, str) and error:
        code = _safe_code(error, refresh)
        logger.warning("grok token refresh refused: %s", code)
        raise AuthRefreshRefused(f"grok token refresh refused: {code}")
    access = body.get("access_token")
    seconds = _expires_in(body)
    if not isinstance(access, str) or not access or seconds is None:
        raise AuthRefreshRefused("grok token refresh did not finish")
    updated = dict(record)
    updated["key"] = access
    updated["expires_at"] = _format_expiry(now + timedelta(seconds=seconds))
    rotated = body.get("refresh_token")
    if isinstance(rotated, str) and rotated:
        updated["refresh_token"] = rotated
    document[name] = updated
    atomic_write_bytes(
        auth,
        json.dumps(document, indent=2, ensure_ascii=False).encode("utf-8"),
        mode=0o600,
    )
    return True


def _credential(document: object) -> tuple[str, dict] | None:
    if not isinstance(document, dict) or len(document) != 1:
        return None
    name, record = next(iter(document.items()))
    if not isinstance(name, str) or not isinstance(record, dict):
        return None
    return name, record


def _needs_refresh(record: Mapping, now: datetime) -> bool:
    refresh = record.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        return False
    expiry = _parse_expiry(record.get("expires_at"))
    if expiry is None:
        return False
    moment = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return expiry <= moment.astimezone(timezone.utc)


def _parse_expiry(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _format_expiry(moment: datetime) -> str:
    utc = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _expires_in(body: Mapping) -> int | None:
    value = body.get("expires_in")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    seconds = int(value)
    if seconds <= 0:
        return None
    return seconds


def _safe_code(error: str, refresh: str) -> str:
    if refresh and refresh in error:
        return "refused"
    if len(error) > 64 or any(not (char.isalnum() or char in "._-") for char in error):
        return "refused"
    return error


class _HttpsRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).startswith("https://"):
            raise AuthRefreshRefused("grok token refresh refused: token endpoint is not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _https_json(
    url: str, *, data: bytes | None, headers: dict[str, str], opener=None
) -> Mapping[str, object]:
    if not url.startswith("https://"):
        raise AuthRefreshRefused("grok token refresh refused: token endpoint is not https")
    request = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310 https only
    if opener is None:
        opener = urllib.request.build_opener(_HttpsRedirect)  # noqa: S310 https only
    try:
        with opener.open(request, timeout=_TIMEOUT_S) as response:
            return _object_or_refuse(response.read(_BODY_CAP))
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(_BODY_CAP)
        except OSError as read_error:
            raise AuthRefreshRefused("grok token refresh did not finish") from read_error
        parsed = _json_object(raw)
        if parsed is None:
            raise AuthRefreshRefused("grok token refresh did not finish") from exc
        return parsed
    except AuthRefreshRefused:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise AuthRefreshRefused("grok token refresh did not finish") from exc


def _object_or_refuse(raw: bytes) -> Mapping[str, object]:
    parsed = _json_object(raw)
    if parsed is None:
        raise AuthRefreshRefused("grok token refresh did not finish")
    return parsed


def _json_object(raw: bytes) -> dict | None:
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(body, dict):
        return None
    return body
