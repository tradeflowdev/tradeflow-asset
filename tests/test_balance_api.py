"""실제 RSA 서명으로 사용자 인증과 본인 계좌 조회 경계를 검증합니다."""

from datetime import datetime, timezone
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import httpx
import jwt
import pytest

from tradeflow_asset import auth, balance_routes
from tradeflow_asset.config import Settings
from tradeflow_asset.main import app
from tradeflow_asset.trading_client import TradingClient


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    # Runner와 로컬 모두 테스트용 키를 새로 만들며 실제 PEM·.env를 읽지 않습니다.
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_path = tmp_path_factory.mktemp("asset-jwt") / "public.pem"
    public_path.write_bytes(private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ))
    return private, public_path


def token(keys, changes=None, *, headers=None, key=None, algorithm="RS256"):
    now = int(time.time())
    claims = {"sub": "42", "iat": now, "exp": now + 900, "iss": "tradeflow-identity",
              "aud": "tradeflow-api", "jti": "test-token-id", "token_type": "access"}
    claims.update(changes or {})
    return jwt.encode(claims, key if key is not None else keys[0], algorithm=algorithm, headers=headers or {"typ": "at+jwt"})


@pytest.fixture
def api(monkeypatch, keys):
    settings = Settings(
        _env_file=None, mode="live", jwt_public_key_path=keys[1],
        database_url="postgresql+psycopg://tradeflow_asset_live:test@localhost/tradeflow_asset_live",
        trading_service_token="asset-test-service-token",
    )
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    monkeypatch.setattr(balance_routes, "get_settings", lambda: settings)
    state = {"requests": [], "status": 200, "error": None}

    def handler(request):
        state["requests"].append(request)
        if state["error"]:
            return httpx.Response(state["status"], json={"error": state["error"]})
        return httpx.Response(200, json={
            "user_id": 42, "credential_id": 7, "fetched_at": datetime.now(timezone.utc).isoformat(),
            "balances": [{"currency": "KRW", "balance": "10000.00000001", "locked": "0",
                          "avg_buy_price": "0", "avg_buy_price_modified": False, "unit_currency": "KRW"}],
        })

    monkeypatch.setattr(balance_routes, "TradingClient", lambda cfg: TradingClient(cfg, transport=httpx.MockTransport(handler)))
    with TestClient(app) as client:
        yield client, settings, state
    auth.load_public_key.cache_clear()


def test_verified_subject_wins_over_arbitrary_query_user_id(api, keys):
    client, _, state = api
    response = client.get("/assets/live/balances?user_id=99", headers={"Authorization": f"Bearer {token(keys)}"})
    assert response.status_code == 200
    assert state["requests"][0].url.path.endswith("/42/balances")
    assert response.json()["balances"][0]["balance"] == "10000.00000001"
    assert set(response.json()) == {"fetched_at", "balances"}
    assert response.headers["Cache-Control"] == "no-store"
    assert "asset-test-service-token" not in response.text
    assert "secret_key" not in response.text


@pytest.mark.parametrize("changes", [
    {"exp": 1}, {"iss": "other-service"}, {"aud": "other-app"},
    {"token_type": "refresh"}, {"sub": "-1"}, {"sub": "0"},
    {"iat": "123"}, {"jti": ""}, {"exp": None},
])
def test_invalid_claims_never_reach_trading(api, keys, changes):
    client, _, state = api
    response = client.get("/assets/live/balances", headers={"Authorization": f"Bearer {token(keys, changes)}"})
    assert response.status_code == 401
    assert state["requests"] == []
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("variant", ["missing", "wrong_signature", "wrong_algorithm", "wrong_type"])
def test_missing_or_forged_token_is_rejected(api, keys, variant):
    client, _, state = api
    if variant == "missing":
        headers = {"X-Service-Token": "asset-test-service-token"}
    else:
        if variant == "wrong_signature":
            encoded = token(keys, key=rsa.generate_private_key(public_exponent=65537, key_size=2048))
        elif variant == "wrong_algorithm":
            encoded = token(keys, key="fake-signing-key-" * 8, algorithm="HS256")
        else:
            encoded = token(keys, headers={"typ": "JWT"})
        headers = {"Authorization": f"Bearer {encoded}"}
    assert client.get("/assets/live/balances", headers=headers).status_code == 401
    assert state["requests"] == []


@pytest.mark.parametrize("status,source,kind,public_status,code", [
    (404, "identity", "not_connected", 409, "upbit_not_connected"),
    (422, "upbit", "key_expired", 422, "upbit_connection_error"),
    (503, "identity", "service_auth", 503, "balance_unavailable"),
    (503, "upbit", "network", 503, "balance_unavailable"),
])
def test_upstream_failure_does_not_become_login_error_or_empty_balance(api, keys, status, source, kind, public_status, code):
    client, _, state = api
    state.update(status=status, error={"source": source, "kind": kind, "message": "private-marker"})
    response = client.get("/assets/live/balances", headers={"Authorization": f"Bearer {token(keys)}"})
    assert response.status_code == public_status
    assert response.json()["error"]["code"] == code
    assert "balances" not in response.json()
    assert "private-marker" not in response.text
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("failure", ["paper", "missing_public_key"])
def test_wrong_execution_mode_or_missing_key_cannot_query_live(api, keys, failure):
    client, settings, state = api
    if failure == "paper":
        settings.mode = "paper"
    else:
        settings.jwt_public_key_path = None
    assert client.get("/assets/live/balances", headers={"Authorization": f"Bearer {token(keys)}"}).status_code == 503
    assert state["requests"] == []
