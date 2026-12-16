"""내부 자금 API의 역할 분리와 원문 비노출을 검증합니다."""
from uuid import uuid4
from fastapi.testclient import TestClient
import pytest
from tradeflow_asset import funding_routes as routes
from tradeflow_asset.config import Settings
from tradeflow_asset.main import app

@pytest.fixture
def api(monkeypatch):
    settings=Settings(_env_file=None,mode="live",
        database_url="postgresql+psycopg://tradeflow_asset_live:unused@localhost/tradeflow_asset_live",
        trading_service_token="read-only",funding_strategy_token="strategy-write",funding_trading_token="trading-write")
    monkeypatch.setattr(routes,"get_settings",lambda:settings)
    calls=[]
    class Service:
        def allocate(self,body):
            calls.append(body)
            return {"state":"held"}
        def reserve(self,body):
            calls.append(body)
            return {"state":"reserved"}
        def transition(self,*args,**kwargs):
            calls.append((args,kwargs))
            return {"state":"released"}
    app.dependency_overrides[routes.get_service]=lambda:Service()
    try:
        with TestClient(app) as client:
            yield client,calls,settings
    finally:
        app.dependency_overrides.pop(routes.get_service,None)


@pytest.mark.parametrize("token",[None,"read-only","trading-write","fake-user-jwt"])
def test_allocation_requires_strategy_role(api,token):
    client,calls,_=api
    response=client.post("/internal/funding/allocations",json={},headers={"X-Service-Token":token} if token else {})
    assert response.status_code==401 and not calls
    assert response.headers["cache-control"]=="no-store"


def test_roles_validation_and_request_body_not_echoed(api):
    client,calls,_=api
    request=dict(user_id=1,allocation_id=str(uuid4()),strategy_id=str(uuid4()),amount="10000")
    response=client.post("/internal/funding/allocations",json=request,headers={"X-Service-Token":"strategy-write"})
    assert response.status_code==200 and len(calls)==1
    request["amount"]=10000
    request["secret"]="never-echo-marker"
    response=client.post("/internal/funding/allocations",json=request,headers={"X-Service-Token":"strategy-write"})
    assert response.status_code==422 and "never-echo-marker" not in response.text
    reserve=dict(user_id=1,allocation_id=str(uuid4()),order_id=str(uuid4()),market="KRW-BTC",budget="10000")
    assert client.post("/internal/funding/reservations",json=reserve,headers={"X-Service-Token":"strategy-write"}).status_code==401
    assert client.post("/internal/funding/reservations",json=reserve,headers={"X-Service-Token":"trading-write"}).status_code==200


def test_equal_tokens_or_paper_mode_fail_closed(api):
    client,_,settings=api
    settings.funding_strategy_token=settings.trading_service_token
    assert client.post("/internal/funding/allocations",json={},headers={"X-Service-Token":"read-only"}).status_code==503
    settings.mode="paper"
    assert client.post("/internal/funding/reservations",json={}).status_code==503
