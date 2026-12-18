"""API contract tests, with the browser login replaced by a fake."""
import pytest
from fastapi.testclient import TestClient

from stellantis_login import main
from stellantis_login.login import InvalidCredentials

AUTH = ("https://idpcvs.citroen.com/am/oauth2/authorize?client_id=abc&response_type=code"
        "&redirect_uri=mymacsdk%3A%2F%2Foauth2redirect%2Ffr&scope=openid")
BODY = {"url": AUTH, "email": "me@example.com", "password": "secret"}


@pytest.fixture
def client(monkeypatch):
    calls = []

    async def fake_get_code(browser, url, redirect_uri, email, password, timeout_s,
                            on_step=None):
        calls.append((url, redirect_uri, email, password))
        for step in ("login_page", "password", "consent", "code"):
            if on_step and (password != "wrong" or step == "login_page"):
                on_step(step)
        if password == "wrong":
            raise InvalidCredentials("Identifiant ou mot de passe invalide [403042]")
        return "CODE123"

    monkeypatch.setattr(main, "get_code", fake_get_code)
    monkeypatch.setattr(main, "API_TOKEN", "")
    main.app.state.browser = None
    c = TestClient(main.app)  # not a context manager: skips launching Chromium
    c.calls = calls
    return c


def test_compat_success_matches_integration_contract(client):
    r = client.post("/", json={**BODY, "timeout_page": 50000, "debug": True})
    assert r.status_code == 200
    assert r.json() == {"code": "CODE123"}
    assert client.calls == [(AUTH, "mymacsdk://oauth2redirect/fr", "me@example.com", "secret")]


def test_compat_error_shape_is_message_and_code(client):
    r = client.post("/", json={**BODY, "password": "wrong"})
    assert r.status_code == 422
    assert r.json() == {"message": "Email or password rejected "
                                   "(Identifiant ou mot de passe invalide [403042])", "code": 422}


def test_only_citroen_by_default(client):
    peugeot = AUTH.replace("idpcvs.citroen.com", "idpcvs.peugeot.com")
    r = client.post("/", json={**BODY, "url": peugeot})
    assert r.status_code == 400
    assert client.calls == []


def test_compat_rejects_foreign_host_without_logging_in(client):
    r = client.post("/", json={**BODY, "url": "https://evil.example/authorize?redirect_uri=x%3A%2F%2Fy"})
    assert r.status_code == 400
    assert r.json()["code"] == 400
    assert client.calls == []


def test_compat_token_via_query(client, monkeypatch):
    monkeypatch.setattr(main, "API_TOKEN", "t0k")
    assert client.post("/", json=BODY).status_code == 401
    assert client.post("/?token=nope", json=BODY).status_code == 401
    assert client.post("/?token=t0k", json=BODY).status_code == 200


def test_v1_code(client):
    r = client.post("/v1/code", json={"authorize_url": AUTH, "email": "me@example.com",
                                      "password": "secret"})
    assert r.json() == {"code": "CODE123", "redirect_uri": "mymacsdk://oauth2redirect/fr"}


def _value(name, **labels):
    from prometheus_client import REGISTRY
    return REGISTRY.get_sample_value(name, labels) or 0


def test_metrics_count_outcomes(client):
    ok0 = _value("stellantis_login_attempts_total", result="ok")
    bad0 = _value("stellantis_login_attempts_total", result="invalid_credentials")
    unauth0 = _value("stellantis_login_attempts_total", result="unauthorized")

    client.post("/", json=BODY)
    assert _value("stellantis_login_attempts_total", result="ok") == ok0 + 1
    assert _value("stellantis_login_last_attempt_success") == 1
    assert _value("stellantis_login_step_seconds_count", step="code") >= 1

    client.post("/", json={**BODY, "password": "wrong"})
    assert _value("stellantis_login_attempts_total", result="invalid_credentials") == bad0 + 1
    assert _value("stellantis_login_last_attempt_success") == 0


def test_rejected_requests_do_not_change_last_success(client, monkeypatch):
    client.post("/", json=BODY)
    monkeypatch.setattr(main, "API_TOKEN", "t0k")
    before = _value("stellantis_login_attempts_total", result="unauthorized")
    client.post("/", json=BODY)
    assert _value("stellantis_login_attempts_total", result="unauthorized") == before + 1
    assert _value("stellantis_login_last_attempt_success") == 1  # unchanged


def test_metrics_endpoint(client):
    r = client.get("/metrics")
    assert r.status_code == 200
    body = r.text
    for name in ("stellantis_login_attempts_total", "stellantis_login_probe_success",
                 "stellantis_login_build_info", "stellantis_login_step_seconds_bucket"):
        assert name in body
    assert "me@example.com" not in body and "secret" not in body
