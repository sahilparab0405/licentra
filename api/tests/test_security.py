from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import Engine

from app.core.errors import PROBLEM_JSON_MEDIA_TYPE, ProblemError, problem_response
from app.core.security import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    clear_csrf_cookie,
    clear_session_cookie,
    cookies_must_be_secure,
    dummy_verify_password,
    generate_csrf_token,
    generate_opaque_token,
    hash_password,
    hash_rate_limit_key,
    hash_token,
    is_origin_allowed,
    needs_rehash,
    normalize_origin,
    set_csrf_cookie,
    set_session_cookie,
    verify_csrf_token,
    verify_password,
)
from app.main import create_app

_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"


def test_argon2id_password_hash_and_verify() -> None:
    pw = "CorrectHorseBatteryStaple!42"
    hashed = hash_password(pw)
    assert hashed.startswith("$argon2id$")
    assert pw not in hashed
    assert verify_password(hashed, pw) is True
    assert verify_password(hashed, "wrong-password") is False
    assert verify_password(hashed, "") is False
    assert verify_password("not-a-valid-hash", pw) is False
    assert needs_rehash(hashed) is False
    assert needs_rehash("not-a-valid-hash") is False
    dummy_verify_password("unknown-user-password")


def test_hash_password_rejects_empty() -> None:
    with pytest.raises(ValueError):
        hash_password("")


def test_opaque_token_and_hash() -> None:
    t1 = generate_opaque_token()
    t2 = generate_opaque_token()
    assert t1 != t2
    assert len(t1) >= 40
    h1 = hash_token(t1)
    assert h1 == hash_token(t1)
    assert h1 != hash_token(t2)
    assert len(h1) == 64
    assert t1 not in h1

    with pytest.raises(ValueError):
        generate_opaque_token(31)
    with pytest.raises(ValueError):
        generate_opaque_token(16)
    with pytest.raises(ValueError):
        hash_token("")


def test_hash_rate_limit_key_is_namespaced_and_hides_identifier() -> None:
    ip = "198.51.100.42"
    k1 = hash_rate_limit_key(_SECRET_KEY, "login", ip)
    k2 = hash_rate_limit_key(_SECRET_KEY, "other", ip)
    k3 = hash_rate_limit_key("different-signing-secret-key-at-least-32", "login", ip)
    assert k1 == hash_rate_limit_key(_SECRET_KEY, "login", ip)
    assert k1 != k2
    assert k1 != k3
    assert ip not in k1
    with pytest.raises(ValueError):
        hash_rate_limit_key("", "login", ip)


def test_csrf_token_bound_to_session_and_secret() -> None:
    session_hash = hash_token(generate_opaque_token())
    other_session_hash = hash_token(generate_opaque_token())
    token = generate_csrf_token(_SECRET_KEY, session_hash)

    assert verify_csrf_token(_SECRET_KEY, session_hash, token, token) is True
    assert verify_csrf_token("", session_hash, token, token) is False
    assert verify_csrf_token(_SECRET_KEY, "", token, token) is False
    assert verify_csrf_token(_SECRET_KEY, session_hash, None, token) is False
    assert verify_csrf_token(_SECRET_KEY, session_hash, token, None) is False
    assert verify_csrf_token(_SECRET_KEY, session_hash, token, "wrong") is False
    assert verify_csrf_token(_SECRET_KEY, session_hash, "wrong", token) is False
    assert verify_csrf_token(_SECRET_KEY, other_session_hash, token, token) is False
    assert (
        verify_csrf_token("other-signing-secret-key-at-least-32-xx", session_hash, token, token)
        is False
    )

    with pytest.raises(ValueError):
        generate_csrf_token("", session_hash)
    with pytest.raises(ValueError):
        generate_csrf_token(_SECRET_KEY, "")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://licentra-8w3.pages.dev", "https://licentra-8w3.pages.dev"),
        ("HTTPS://LICENTRA-8W3.PAGES.DEV/", "https://licentra-8w3.pages.dev"),
        ("http://localhost:5173", "http://localhost:5173"),
        ("http://[::1]:5173/", "http://[::1]:5173"),
        ("", None),
        ("null", None),
        ("ftp://licentra-8w3.pages.dev", None),
        ("https://licentra-8w3.pages.dev/path", None),
        ("https://licentra-8w3.pages.dev?a=1", None),
        ("https://licentra-8w3.pages.dev#frag", None),
        ("https://user:pass@licentra-8w3.pages.dev", None),
        ("https://licentra-8w3.pages.dev:99999", None),
        ("https://licentra-8w3.pages.dev:abc", None),
    ],
)
def test_normalize_origin(raw: str, expected: str | None) -> None:
    assert normalize_origin(raw) == expected


@pytest.mark.parametrize(
    ("incoming", "allowed", "expected"),
    [
        ("https://licentra-8w3.pages.dev", "https://licentra-8w3.pages.dev", True),
        ("HTTPS://LICENTRA-8W3.PAGES.DEV/", "https://licentra-8w3.pages.dev", True),
        (None, "https://licentra-8w3.pages.dev", False),
        ("null", "https://licentra-8w3.pages.dev", False),
        ("http://licentra-8w3.pages.dev", "https://licentra-8w3.pages.dev", False),
        ("https://licentra-8w3.pages.dev:8443", "https://licentra-8w3.pages.dev", False),
        ("https://licentra-8w3.pages.dev.evil.example", "https://licentra-8w3.pages.dev", False),
        ("https://evil.example", "https://licentra-8w3.pages.dev", False),
    ],
)
def test_is_origin_allowed(incoming: str | None, allowed: str, expected: bool) -> None:
    assert is_origin_allowed(incoming, allowed) is expected


def test_cookie_helpers_set_required_flags() -> None:
    assert cookies_must_be_secure("demo") is True
    assert cookies_must_be_secure("full") is True
    assert cookies_must_be_secure("local") is False

    response = Response()
    set_session_cookie(response, "opaque-session", max_age=3600, secure=True)
    set_csrf_cookie(response, "csrf-value", max_age=3600, secure=True)
    cookies = response.headers.getlist("set-cookie")
    assert len(cookies) == 2

    session_header = next(c for c in cookies if c.startswith(f"{SESSION_COOKIE_NAME}="))
    csrf_header = next(c for c in cookies if c.startswith(f"{CSRF_COOKIE_NAME}="))

    assert "HttpOnly" in session_header
    assert "Secure" in session_header
    assert "SameSite=lax" in session_header
    assert "Path=/" in session_header
    assert "Max-Age=3600" in session_header

    assert "HttpOnly" not in csrf_header
    assert "Secure" in csrf_header
    assert "SameSite=lax" in csrf_header
    assert "Path=/" in csrf_header

    cleared = Response()
    clear_session_cookie(cleared, secure=True)
    clear_csrf_cookie(cleared, secure=True)
    cleared_cookies = cleared.headers.getlist("set-cookie")
    assert len(cleared_cookies) == 2

    cleared_session = next(c for c in cleared_cookies if c.startswith(f"{SESSION_COOKIE_NAME}="))
    cleared_csrf = next(c for c in cleared_cookies if c.startswith(f"{CSRF_COOKIE_NAME}="))

    assert "Max-Age=0" in cleared_session
    assert "HttpOnly" in cleared_session
    assert "Secure" in cleared_session
    assert "SameSite=lax" in cleared_session
    assert "Path=/" in cleared_session

    assert "Max-Age=0" in cleared_csrf
    assert "HttpOnly" not in cleared_csrf
    assert "Secure" in cleared_csrf
    assert "SameSite=lax" in cleared_csrf
    assert "Path=/" in cleared_csrf


def test_problem_json_response_and_handler() -> None:
    res = problem_response(
        status_code=429,
        code="rate_limited",
        title="Too many requests",
        detail="Try again later.",
        headers={"Retry-After": "900"},
    )
    assert res.status_code == 429
    assert res.media_type == PROBLEM_JSON_MEDIA_TYPE
    assert res.headers["retry-after"] == "900"

    fake_engine = MagicMock(spec=Engine)
    app = create_app(engine=fake_engine, startup_check=lambda _eng: None)

    @app.get("/_test/problem")
    def raise_problem() -> None:
        raise ProblemError(
            status_code=403,
            code="csrf_invalid",
            title="CSRF verification failed",
        )

    with TestClient(app) as client:
        response = client.get("/_test/problem")
    assert response.status_code == 403
    assert response.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert response.json() == {
        "type": "about:blank",
        "title": "CSRF verification failed",
        "status": 403,
        "code": "csrf_invalid",
    }


def test_http_and_validation_errors_return_safe_problem_json() -> None:
    class _LoginInput(BaseModel):
        email: str
        password: str
        age: int

    fake_engine = MagicMock(spec=Engine)
    app = create_app(engine=fake_engine, startup_check=lambda _eng: None)

    @app.get("/_test/http-error")
    def raise_http_error() -> None:
        raise HTTPException(
            status_code=403,
            detail="sensitive-internal-detail",
            headers={"X-Custom": "kept"},
        )

    @app.post("/_test/validate")
    def validate_body(payload: _LoginInput) -> dict[str, str]:
        return {"email": payload.email}

    with TestClient(app) as client:
        not_found = client.get("/_test/does-not-exist")
        method_not_allowed = client.delete("/api/v1/healthz")
        http_err = client.get("/_test/http-error")
        validation_err = client.post(
            "/_test/validate",
            json={"email": "u@example.com", "password": "top-secret-password", "age": "bad"},
        )

    assert not_found.status_code == 404
    assert not_found.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert not_found.json()["code"] == "not_found"

    assert method_not_allowed.status_code == 405
    assert method_not_allowed.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert method_not_allowed.json()["code"] == "method_not_allowed"
    assert "allow" in method_not_allowed.headers

    assert http_err.status_code == 403
    assert http_err.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert http_err.headers["x-custom"] == "kept"
    assert http_err.json()["code"] == "forbidden"
    assert "sensitive-internal-detail" not in http_err.text

    assert validation_err.status_code == 422
    assert validation_err.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert validation_err.json() == {
        "type": "about:blank",
        "title": "Request validation failed",
        "status": 422,
        "code": "validation_error",
        "detail": "One or more request fields are invalid.",
    }
    assert "top-secret-password" not in validation_err.text
