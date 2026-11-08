"""Refresh of a grok access token that is already expired. No network."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_hats.surfaces.grok import auth_refresh
from ai_hats.surfaces.grok.auth_refresh import (
    AuthRefreshRefused,
    post_form,
    refresh_expired_auth,
)
from ai_hats.surfaces.grok.provider import GrokSurface
from ai_hats.surfaces.grok.runtime_hooks import bind_session_store
from ai_hats.surfaces.plan import LaunchFlags

_NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
_PAST = "2026-11-03T20:39:31.000000Z"
_ISSUER = "https://idp.example"
_CLIENT = "client-1"
_RECORD = f"{_ISSUER}::{_CLIENT}"


def _document(*, expires_at: str, refresh: str = "old-refresh", key: str = "old-access") -> dict:
    return {
        _RECORD: {
            "key": key,
            "auth_mode": "oidc",
            "create_time": "2026-11-01T00:00:00.000000Z",
            "user_id": "user-1",
            "refresh_token": refresh,
            "expires_at": expires_at,
            "oidc_issuer": _ISSUER,
            "oidc_client_id": _CLIENT,
            "team_zero_data_retention": False,
        }
    }


def _write(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2))
    path.chmod(0o600)


def test_expired_token_is_exchanged_once_into_the_persistent_file(tmp_path: Path) -> None:
    persistent = tmp_path / "real" / "auth.json"
    original = _document(expires_at=_PAST)
    _write(persistent, original)
    session = tmp_path / "session"
    session.mkdir()
    link = session / "auth.json"
    link.symlink_to(persistent)
    posts: list[tuple[str, dict[str, str]]] = []
    discovery: list[str] = []

    def discover(url: str) -> dict:
        discovery.append(url)
        return {"token_endpoint": "https://idp.example/oauth/token"}

    def post(url: str, form: dict[str, str]) -> dict:
        posts.append((url, dict(form)))
        return {
            "access_token": "new-access",
            "expires_in": 21600,
            "refresh_token": "new-refresh",
        }

    wrote = refresh_expired_auth(session, post, now=_NOW, discover=discover)

    assert wrote is True
    assert discovery == [f"{_ISSUER}/.well-known/openid-configuration"]
    assert posts == [
        (
            "https://idp.example/oauth/token",
            {
                "grant_type": "refresh_token",
                "refresh_token": "old-refresh",  # noqa: S105 fixture, not a credential
                "client_id": _CLIENT,
            },
        )
    ]
    assert link.is_symlink()
    saved = json.loads(link.read_text())
    assert saved == json.loads(persistent.read_text())
    record = saved[_RECORD]
    assert record["key"] == "new-access"
    assert record["refresh_token"] == "new-refresh"  # noqa: S105 fixture, not a credential
    assert datetime.fromisoformat(
        record["expires_at"].replace("Z", "+00:00")
    ) > datetime.fromisoformat(_PAST.replace("Z", "+00:00"))
    untouched = {
        field: original[_RECORD][field]
        for field in original[_RECORD]
        if field not in {"key", "refresh_token", "expires_at"}
    }
    assert {field: record[field] for field in untouched} == untouched
    assert persistent.stat().st_mode & 0o777 == 0o600


def _transport(posts: list, body: dict):
    def discover(url: str) -> dict:
        return {"token_endpoint": "https://idp.example/oauth/token", "seen": url}

    def post(url: str, form: dict[str, str]) -> dict:
        posts.append((url, dict(form)))
        return body

    return discover, post


def test_a_live_token_sends_nothing(tmp_path: Path) -> None:
    persistent = tmp_path / "auth.json"
    _write(persistent, _document(expires_at="2026-11-09T00:00:00.000000Z"))
    before = persistent.read_bytes()
    posts: list = []
    discover, post = _transport(posts, {"access_token": "new-access", "expires_in": 21600})

    wrote = refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover)

    assert wrote is False
    assert posts == []
    assert persistent.read_bytes() == before


def test_invalid_grant_leaves_every_byte_and_names_the_refusal(tmp_path: Path, caplog) -> None:
    persistent = tmp_path / "auth.json"
    _write(persistent, _document(expires_at=_PAST))
    before = persistent.read_bytes()
    posts: list = []

    def discover(url: str) -> dict:
        return {"token_endpoint": "https://idp.example/oauth/token"}

    def post(url: str, form: dict[str, str]) -> dict:
        posts.append(url)
        return {"error": "invalid_grant", "error_description": "sees old-refresh in the body"}

    with (
        caplog.at_level("WARNING"),
        pytest.raises(AuthRefreshRefused, match="invalid_grant") as caught,
    ):
        refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover)

    assert posts == ["https://idp.example/oauth/token"]
    assert persistent.read_bytes() == before
    assert "old-refresh" not in str(caught.value)
    assert "old-access" not in str(caught.value)
    assert "old-refresh" not in caplog.text
    assert "old-access" not in caplog.text


def test_a_second_call_does_not_send_the_spent_refresh_token(tmp_path: Path) -> None:
    persistent = tmp_path / "auth.json"
    _write(persistent, _document(expires_at=_PAST))
    posts: list = []
    discover, post = _transport(
        posts,
        {"access_token": "new-access", "expires_in": 21600, "refresh_token": "new-refresh"},
    )

    assert refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover) is True
    assert refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover) is False

    assert len(posts) == 1


def test_a_timeout_leaves_the_file_and_refuses(tmp_path: Path) -> None:
    persistent = tmp_path / "auth.json"
    _write(persistent, _document(expires_at=_PAST))
    before = persistent.read_bytes()

    def discover(url: str) -> dict:
        return {"token_endpoint": "https://idp.example/oauth/token"}

    def post(url: str, form: dict[str, str]) -> dict:
        raise TimeoutError("timed out")

    with pytest.raises(AuthRefreshRefused, match="did not finish"):
        refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover)

    assert persistent.read_bytes() == before

    def discover_down(url: str) -> dict:
        raise TimeoutError("timed out")

    def post_forbidden(url: str, form: dict[str, str]) -> dict:
        raise AssertionError("token endpoint was called after discovery failed")

    with pytest.raises(AuthRefreshRefused, match="did not finish"):
        refresh_expired_auth(tmp_path, post_forbidden, now=_NOW, discover=discover_down)

    assert persistent.read_bytes() == before


def test_a_file_that_cannot_be_exchanged_is_left_alone(tmp_path: Path) -> None:
    posts: list = []
    discover, post = _transport(posts, {"access_token": "new-access", "expires_in": 21600})

    assert refresh_expired_auth(tmp_path / "missing", post, now=_NOW, discover=discover) is False

    persistent = tmp_path / "auth.json"
    _write(persistent, _document(expires_at=_PAST, refresh=""))
    before = persistent.read_bytes()
    assert refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover) is False
    assert persistent.read_bytes() == before

    persistent.write_text(json.dumps(_document(expires_at="not-a-date")))
    before = persistent.read_bytes()
    assert refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover) is False
    assert persistent.read_bytes() == before

    persistent.write_text("{")
    before = persistent.read_bytes()
    assert refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover) is False
    assert persistent.read_bytes() == before
    assert posts == []


def test_a_response_without_a_new_refresh_token_keeps_the_old_one(tmp_path: Path) -> None:
    persistent = tmp_path / "auth.json"
    _write(persistent, _document(expires_at=_PAST))
    posts: list = []
    discover, post = _transport(posts, {"access_token": "new-access", "expires_in": 21600})

    assert refresh_expired_auth(tmp_path, post, now=_NOW, discover=discover) is True

    record = json.loads(persistent.read_text())[_RECORD]
    assert record["key"] == "new-access"
    assert record["refresh_token"] == "old-refresh"  # noqa: S105 fixture, not a credential


def _flags(session: Path) -> LaunchFlags:
    return LaunchFlags(
        session_id="sid",
        session_dir=session,
        trace_path="t",
        root_pid="1",
        provider_session_id="",
    )


def _plant(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    real = tmp_path / "real"
    session = tmp_path / "session"
    work = tmp_path / "work"
    session.mkdir()
    work.mkdir()
    monkeypatch.setenv("GROK_HOME", str(real))
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    persistent = real / "auth.json"
    _write(persistent, _document(expires_at=_PAST))
    (session / "auth.json").symlink_to(persistent)
    return session, work, persistent


def test_prepare_launch_exchanges_before_binding_the_session_store(
    tmp_path: Path, monkeypatch
) -> None:
    session, work, persistent = _plant(tmp_path, monkeypatch)
    order: list[str] = []

    def discover(url: str) -> dict:
        return {"token_endpoint": "https://idp.example/oauth/token"}

    def post(url: str, form: dict[str, str]) -> dict:
        order.append("post")
        return {"access_token": "new-access", "expires_in": 21600, "refresh_token": "new-refresh"}

    def bind(*args, **kwargs):
        order.append("bind")
        return bind_session_store(*args, **kwargs)

    monkeypatch.setattr(auth_refresh, "discover_document", discover)
    monkeypatch.setattr(auth_refresh, "post_form", post)
    monkeypatch.setattr("ai_hats.surfaces.grok.runtime_hooks.bind_session_store", bind)

    GrokSurface().prepare_launch(
        SimpleNamespace(env={"GROK_HOME": str(session)}),
        _flags(session),
        layout=SimpleNamespace(cwd=work),
    )

    assert order.index("post") < order.index("bind")
    assert json.loads(persistent.read_text())[_RECORD]["key"] == "new-access"
    assert (session / "auth.json").is_symlink()


def test_an_api_key_in_the_launch_env_sends_nothing(tmp_path: Path, monkeypatch) -> None:
    session, work, persistent = _plant(tmp_path, monkeypatch)
    before = persistent.read_bytes()
    posts: list = []

    def post(url: str, form: dict[str, str]) -> dict:
        posts.append(url)
        return {"access_token": "new-access", "expires_in": 21600}

    monkeypatch.setattr(auth_refresh, "post_form", post)
    monkeypatch.setattr(
        auth_refresh,
        "discover_document",
        lambda url: {"token_endpoint": "https://idp.example/oauth/token"},
    )

    GrokSurface().prepare_launch(
        SimpleNamespace(env={"GROK_HOME": str(session), "XAI_API_KEY": "present"}),
        _flags(session),
        layout=SimpleNamespace(cwd=work),
    )

    assert posts == []
    assert persistent.read_bytes() == before


def test_a_refusal_at_launch_leaves_the_file_and_stops(tmp_path: Path, monkeypatch) -> None:
    session, work, persistent = _plant(tmp_path, monkeypatch)
    before = persistent.read_bytes()
    order: list[str] = []

    def post(url: str, form: dict[str, str]) -> dict:
        order.append("post")
        return {"error": "invalid_grant"}

    def bind(*args, **kwargs):
        order.append("bind")

    monkeypatch.setattr(auth_refresh, "post_form", post)
    monkeypatch.setattr(
        auth_refresh,
        "discover_document",
        lambda url: {"token_endpoint": "https://idp.example/oauth/token"},
    )
    monkeypatch.setattr("ai_hats.surfaces.grok.runtime_hooks.bind_session_store", bind)

    with pytest.raises(AuthRefreshRefused, match="invalid_grant"):
        GrokSurface().prepare_launch(
            SimpleNamespace(env={"GROK_HOME": str(session)}),
            _flags(session),
            layout=SimpleNamespace(cwd=work),
        )

    assert order == ["post"]
    assert persistent.read_bytes() == before
    assert (session / "auth.json").is_symlink()


class _Body:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, _limit: int) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> bool:
        return False


def test_post_form_sends_one_urlencoded_request(monkeypatch) -> None:
    captured: dict = {}
    rotated = "rt-value"

    class _Opener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            captured["data"] = request.data
            captured["timeout"] = timeout
            captured["content_type"] = request.get_header("Content-type")
            return _Body(b'{"access_token":"a","expires_in":60}')

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args, **_kwargs: _Opener())

    body = post_form(
        "https://idp.example/oauth/token",
        {"grant_type": "refresh_token", "refresh_token": rotated, "client_id": _CLIENT},
    )

    assert body == {"access_token": "a", "expires_in": 60}
    assert captured["url"] == "https://idp.example/oauth/token"
    assert captured["timeout"] == 15
    assert captured["content_type"] == "application/x-www-form-urlencoded"
    assert (
        captured["data"]
        == urllib.parse.urlencode(
            {"grant_type": "refresh_token", "refresh_token": rotated, "client_id": _CLIENT}
        ).encode()
    )


def test_post_form_returns_an_oauth_error_body(monkeypatch) -> None:
    class _Opener:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(
                request.full_url,
                400,
                "Bad Request",
                hdrs=None,
                fp=io.BytesIO(b'{"error":"invalid_grant"}'),
            )

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args, **_kwargs: _Opener())

    assert post_form(
        "https://idp.example/oauth/token",
        {"grant_type": "refresh_token", "client_id": _CLIENT},
    ) == {"error": "invalid_grant"}


def test_post_form_refuses_a_cleartext_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("opener built")),
    )

    with pytest.raises(AuthRefreshRefused, match="not https"):
        post_form("http://idp.example/oauth/token", {"grant_type": "refresh_token"})
