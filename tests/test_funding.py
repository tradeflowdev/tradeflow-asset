"""임시 PostgreSQL 스키마에서 배정·예약 경쟁 및 보존을 검증합니다."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import UUID, uuid4
from decimal import Decimal
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema
from alembic import command
from alembic.config import Config


@pytest.fixture
def f(monkeypatch):
    raw = os.getenv("TRADEFLOW_TEST_MIGRATION_DATABASE_URL")
    if not raw:
        pytest.skip("명시적인 로컬 테스트 DB가 필요합니다.")
    url = make_url(raw)
    assert url.host in {"localhost","127.0.0.1"} and url.database in {"postgres","tradeflow_migration_test"}
    monkeypatch.setenv("TRADEFLOW_ASSET_ENV_FILE","/dev/null")
    monkeypatch.setenv("TRADEFLOW_ASSET_DATABASE_URL","postgresql+psycopg://tradeflow_asset_paper:unused@localhost/tradeflow_asset_paper")
    from tradeflow_asset.config import get_settings
    get_settings.cache_clear()
    from tradeflow_asset.funding_service import FundingService, FundingError
    from tradeflow_asset.funding_contracts import AllocationRequest, ReservationRequest
    from tradeflow_asset.trading_client import BalanceSnapshot, OrderTerms
    admin = create_engine(url,hide_parameters=True)
    schema = "tf18_test_"+uuid4().hex
    with admin.begin() as c:c.execute(CreateSchema(schema))
    engine = create_engine(url,hide_parameters=True,connect_args={"options":f"-c search_path={schema} -c lock_timeout=5000 -c statement_timeout=10000"})
    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root/"alembic.ini"));cfg.set_main_option("script_location",str(root/"alembic"))
    try:
        with engine.connect() as c:
            cfg.attributes["connection"]=c;command.upgrade(cfg,"head");command.check(cfg)
        state=NS(balance="30000",credential=7,stale=False,fail=False,calls=0)
        def fetch(user,market=None):
            state.calls+=1
            if state.fail:raise FundingError("fetch_failure")
            base=dict(user_id=user,credential_id=state.credential,fetched_at=datetime.now(UTC)-timedelta(days=int(state.stale)))
            if market:return OrderTerms(**base,market=market,fee_rate="0.0005",min_total="5000",max_total="1000000",available=state.balance)
            return BalanceSnapshot(**base,balances=[dict(currency="KRW",balance=state.balance,locked="0",avg_buy_price="0",avg_buy_price_modified=False,unit_currency="KRW")])
        aid,sid=uuid4(),uuid4()
        def alloc(amount="20000",allocation=aid,strategy=sid):
            return AllocationRequest(user_id=1,allocation_id=allocation,strategy_id=strategy,amount=amount)
        def reserve(budget="10000",order=None,user=1):
            return ReservationRequest(user_id=user,allocation_id=aid,order_id=order or uuid4(),market="KRW-BTC",budget=budget)
        yield NS(service=FundingService(sessionmaker(engine,expire_on_commit=False),fetch),error=FundingError,
                 state=state,alloc=alloc,reserve=reserve,aid=aid,engine=engine,cfg=cfg)
    finally:
        engine.dispose()
        with admin.begin() as c:c.execute(DropSchema(schema,cascade=True))
        admin.dispose();get_settings.cache_clear()


def test_allocation_idempotency_and_generation(f):
    req=f.alloc();f.service.allocate(req);calls=f.state.calls
    assert f.service.allocate(req)["state"]=="held" and f.state.calls==calls
    with pytest.raises(f.error):f.service.allocate(f.alloc(amount="25000"))
    f.service.transition(1,f.aid,allocation=True)
    new=f.alloc(allocation=uuid4());f.service.allocate(new)
    f.service.transition(1,f.aid,allocation=True)
    assert f.service.allocate(new)["state"]=="held"


def test_allocation_race(f):
    def run(req):
        try:f.service.allocate(req);return "ok"
        except f.error as e:return e.code
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(run,[f.alloc(allocation=uuid4(),strategy=uuid4()) for _ in range(2)]))
    assert sorted(results)==["insufficient_funds","ok"]


def test_fee_budget_duplicate_release(f):
    f.service.allocate(f.alloc());req=f.reserve();r=f.service.reserve(req)
    assert Decimal(r["order_amount"])==Decimal("9995")
    assert Decimal(r["fee_reserve"])==Decimal("4.99750000")
    assert Decimal(r["order_amount"])+Decimal(r["fee_reserve"])<=Decimal(r["budget"])
    calls=f.state.calls
    assert f.service.reserve(req)["order_id"]==r["order_id"] and f.state.calls==calls
    with pytest.raises(f.error):f.service.reserve(f.reserve(budget="12000",order=req.order_id))
    with pytest.raises(f.error):f.service.transition(1,f.aid,allocation=True)
    f.service.transition(1,req.order_id)
    assert f.service.reserve(req)["state"]=="released"
    f.service.transition(1,f.aid,allocation=True)


def test_reservation_race_and_sealed_release(f):
    f.service.allocate(f.alloc(amount="10000"))
    def run(req):
        try:return f.service.reserve(req)
        except f.error as e:return e.code
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(run,[f.reserve(),f.reserve()]))
    assert sum(isinstance(r,dict) for r in results)==1 and "insufficient_allocation" in results
    order=UUID(next(r for r in results if isinstance(r,dict))["order_id"])
    assert f.service.transition(1,order,seal=True)["state"]=="sealed"
    assert f.service.transition(1,order,seal=True)["state"]=="sealed"
    with pytest.raises(f.error) as e:f.service.transition(1,order)
    assert e.value.code=="execution_reconciliation_required"
    with pytest.raises(f.error):f.service.transition(1,f.aid,allocation=True)


@pytest.mark.parametrize("case,code",[("connection","connection_changed"),("stale","snapshot_mismatch"),("balance","reconciliation_required"),("failure","fetch_failure")])
def test_failure_never_leaves_reservation(f,case,code):
    f.service.allocate(f.alloc())
    if case=="connection":f.state.credential=8
    elif case=="stale":f.state.stale=True
    elif case=="balance":f.state.balance="100"
    else:f.state.fail=True
    with pytest.raises(f.error) as e:f.service.reserve(f.reserve())
    assert e.value.code==code
    with f.engine.connect() as c:assert c.scalar(text("SELECT count(*) FROM fund_reservations"))==0


def test_owner_minimum_and_downgrade(f):
    f.service.allocate(f.alloc())
    with pytest.raises(f.error):f.service.reserve(f.reserve(user=2))
    with pytest.raises(f.error) as e:f.service.reserve(f.reserve(budget="5000"))
    assert e.value.code=="order_conditions"
    with f.engine.begin() as c:c.execute(text("INSERT INTO accounts(user_id,cash_balance) VALUES(17,123.5)"))
    with f.engine.connect() as c:
        f.cfg.attributes["connection"]=c;command.downgrade(f.cfg,"0002")
        assert c.scalar(text("SELECT cash_balance FROM accounts WHERE user_id=17"))==Decimal("123.5")
        c.commit();command.upgrade(f.cfg,"head");command.check(f.cfg)
