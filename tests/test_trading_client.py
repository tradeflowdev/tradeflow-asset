"""Asset 경계에서 회원 혼동·키 혼입·금액 정밀도와 장애 분류를 검증합니다."""

import asyncio
from decimal import Decimal

import httpx
import pytest

from tradeflow_asset.config import Settings
from tradeflow_asset.trading_client import TradingClient, TradingBalanceError


PAYLOAD = {
    "user_id": 42, "credential_id": 7, "fetched_at": "2026-12-15T05:00:00Z",
    "balances": [{"currency": "BTC", "balance": "0.1234567890123456789012345",
                  "locked": "0", "avg_buy_price": "100000000.01",
                  "avg_buy_price_modified": False, "unit_currency": "KRW"}],
}


def settings(mode="live", token="asset-test-only"):
    return Settings(
        _env_file=None, mode=mode, trading_service_token=token,
        database_url=f"postgresql+psycopg://tradeflow_asset_{mode}:test@localhost/tradeflow_asset_{mode}",
    )


def fetch(handler):
    async def run():
        async with TradingClient(settings(), transport=httpx.MockTransport(handler)) as client:
            return await client.get_balances(42)
    return asyncio.run(run())


def test_own_member_balance_preserves_precision_and_uses_only_asset_token():
    def handler(request):
        assert str(request.url) == "http://trading-live:8000/internal/accounts/upbit/42/balances"
        assert request.headers["X-Service-Token"] == "asset-test-only"
        assert "Authorization" not in request.headers
        return httpx.Response(200, json=PAYLOAD)
    snapshot = fetch(handler)
    assert snapshot.balances[0].balance == Decimal(PAYLOAD["balances"][0]["balance"])
    assert snapshot.user_id == 42


@pytest.mark.parametrize("payload", [
    PAYLOAD | {"user_id": 99}, PAYLOAD | {"secret_key": "private-marker"},
    PAYLOAD | {"balances": [PAYLOAD["balances"][0] | {"balance": 0.1}]},
    PAYLOAD | {"balances": [PAYLOAD["balances"][0] | {"locked": "NaN"}]},
    PAYLOAD | {"balances": PAYLOAD["balances"] * 2},
])
def test_other_members_or_malformed_payload_never_becomes_a_balance(payload):
    with pytest.raises(TradingBalanceError) as caught:
        fetch(lambda request: httpx.Response(200, json=payload))
    assert caught.value.source == "trading"
    assert caught.value.kind == "invalid_response"
    assert "private-marker" not in str(caught.value)


@pytest.mark.parametrize("mode,token", [("paper", "asset-test-only"), ("live", None)])
def test_paper_or_missing_token_is_rejected_before_http(mode, token):
    with pytest.raises(TradingBalanceError) as caught:
        TradingClient(settings(mode, token))
    assert caught.value.kind == "configuration"


@pytest.mark.parametrize("status,source,kind,expected_source,expected_kind", [
    (401, "upbit", "key_expired", "trading", "service_auth"),
    (404, "identity", "not_connected", "identity", "not_connected"),
    (503, "identity", "service_auth", "identity", "service_auth"),
    (422, "upbit", "key_expired", "upbit", "key_expired"),
    (503, "upbit", "network", "upbit", "network"),
    (503, "upbit", "private-marker", "trading", "unavailable"),
    (302, "upbit", "key_expired", "trading", "unavailable"),
])
def test_errors_preserve_known_origin_and_never_echo_external_message(status, source, kind, expected_source, expected_kind):
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(status, json={"error": {"source": source, "kind": kind, "message": "private-marker"}}, headers={"Location": "https://example.com"})
    with pytest.raises(TradingBalanceError) as caught:
        fetch(handler)
    assert (caught.value.source, caught.value.kind) == (expected_source, expected_kind)
    assert "private-marker" not in str(caught.value)
    assert len(requests) == 1


def test_timeout_is_not_treated_as_upbit_key_failure():
    def handler(request):
        raise httpx.ReadTimeout("private-marker", request=request)
    with pytest.raises(TradingBalanceError) as caught:
        fetch(handler)
    assert (caught.value.source, caught.value.kind) == ("trading", "network")
    assert not hasattr(caught.value, "request")
    assert "private-marker" not in str(caught.value)
