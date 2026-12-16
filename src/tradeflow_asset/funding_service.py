"""계좌 잠금 안에서 새 거래소 조회와 배정·예약·해제를 처리합니다."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from tradeflow_asset.funding_models import Allocation, FundingAccount, Reservation
from tradeflow_asset.funding_contracts import AllocationRequest, ReservationRequest, FundingError
from tradeflow_asset.trading_client import TradingClient
from tradeflow_asset.config import get_settings




def plan_buy(budget: Decimal, fee_rate: Decimal, minimum: Decimal, maximum: Decimal):
    # 배정금에 수수료를 포함합니다. 주문금은 원 단위 내림, 수수료는 DB 정밀도로 올림합니다.
    with localcontext() as context:
        context.prec = 60
        order = (budget / (1 + fee_rate)).quantize(Decimal("1"), rounding=ROUND_FLOOR)
        fee = (order * fee_rate).quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)
        if order < minimum or order > maximum or order + fee > budget:
            raise FundingError("order_conditions")
        return order, fee


def snapshot(user_id, market=None):
    # 호출은 FastAPI 작업 스레드에서 실행합니다. 네트워크 중에도 같은 계좌 DB 잠금을 유지합니다.
    async def fetch():
        async with TradingClient(get_settings()) as client:
            return await (client.get_order_terms(user_id, market) if market else client.get_balances(user_id))
    return asyncio.run(fetch())


class FundingService:
    def __init__(self, session_factory, fetch=snapshot):
        self.sessions, self.fetch = session_factory, fetch

    def _lock(self, session, user_id, credential_id=None):
        # 최초 생성 경합도 INSERT ON CONFLICT 뒤 동일 사용자 행 잠금으로 직렬화합니다.
        if credential_id is not None:
            session.execute(insert(FundingAccount).values(
                user_id=user_id, credential_id=credential_id,
            ).on_conflict_do_nothing())
        row = session.get(FundingAccount, user_id, with_for_update=True)
        if row is None:
            raise FundingError("allocation_not_found")
        return row

    def _fresh(self, response, user_id, started, account=None):
        if response.user_id != user_id or response.fetched_at < started or response.fetched_at > datetime.now(UTC):
            raise FundingError("snapshot_mismatch")
        if account and response.credential_id != account.credential_id:
            # 키 교체 뒤 기존 배정·포지션을 다른 계좌에 자동 연결하지 않습니다.
            raise FundingError("connection_changed")

    def _total(self, session, user_id):
        return session.scalar(select(func.coalesce(func.sum(Allocation.amount), 0)).where(
            Allocation.user_id == user_id, Allocation.state == "held"))

    def allocate(self, request: AllocationRequest):
        with localcontext() as context, self.sessions.begin() as session:
            context.prec = 60
            # 초기 연결 ID 확보 뒤 반드시 계좌 잠금 안에서 새로 조회하여 판단합니다.
            if session.get(FundingAccount, request.user_id) is None:
                initial = self.fetch(request.user_id)
                if initial.user_id != request.user_id:
                    raise FundingError("snapshot_mismatch")
                self._lock(session, request.user_id, initial.credential_id)
            account = self._lock(session, request.user_id)
            old = session.get(Allocation, request.allocation_id)
            if old is not None:
                if (old.user_id, old.strategy_id, old.amount) != (request.user_id, request.strategy_id, request.amount):
                    raise FundingError("idempotency_conflict")
                return self.allocation_data(old)
            if session.scalar(select(Allocation.id).where(
                    Allocation.strategy_id == request.strategy_id, Allocation.state == "held")):
                raise FundingError("strategy_already_allocated")
            started = datetime.now(UTC)
            current = self.fetch(request.user_id)
            self._fresh(current, request.user_id, started, account)
            krw = next((b for b in current.balances if b.currency == "KRW"), None)
            available = krw.balance if krw else Decimal(0)
            if self._total(session, request.user_id) + request.amount > available:
                raise FundingError("insufficient_funds")
            item = Allocation(id=request.allocation_id, user_id=request.user_id,
                              strategy_id=request.strategy_id, amount=request.amount, state="held")
            session.add(item)
            session.flush()
            return self.allocation_data(item)

    def reserve(self, request: ReservationRequest):
        with localcontext() as context, self.sessions.begin() as session:
            context.prec = 60
            account = self._lock(session, request.user_id)
            allocation = session.get(Allocation, request.allocation_id)
            if allocation is None or allocation.user_id != request.user_id:
                raise FundingError("allocation_not_found")
            old = session.get(Reservation, request.order_id)
            if old is not None:
                if (old.allocation_id, old.market, old.budget) != (request.allocation_id, request.market, request.budget):
                    raise FundingError("idempotency_conflict")
                return self.reservation_data(old)
            if allocation.state != "held":
                raise FundingError("allocation_released")
            started = datetime.now(UTC)
            terms = self.fetch(request.user_id, request.market)
            self._fresh(terms, request.user_id, started, account)
            # 이미 거래소에 잠긴 금액을 가용 잔고로 더하지 않습니다. 미정산/잔고 감소는 보수적으로 차단합니다.
            if self._total(session, request.user_id) > terms.available:
                raise FundingError("reconciliation_required")
            used = session.scalar(select(func.coalesce(func.sum(Reservation.budget), 0)).where(
                Reservation.allocation_id == allocation.id, Reservation.state != "released"))
            if used + request.budget > allocation.amount:
                raise FundingError("insufficient_allocation")
            order, fee = plan_buy(request.budget, terms.fee_rate, terms.min_total, terms.max_total)
            row = Reservation(order_id=request.order_id, allocation_id=allocation.id, market=request.market,
                              budget=request.budget, order_amount=order, fee_reserve=fee,
                              fee_rate=terms.fee_rate, state="reserved")
            session.add(row)
            session.flush()
            return self.reservation_data(row)

    def transition(self, user_id: int, item_id: UUID, *, allocation=False, seal=False):
        with localcontext() as context, self.sessions.begin() as session:
            context.prec = 60
            self._lock(session, user_id)
            if allocation:
                row = session.get(Allocation, item_id)
                if row is None or row.user_id != user_id:
                    raise FundingError("allocation_not_found")
                count = session.scalar(select(func.count()).select_from(Reservation).where(
                    Reservation.allocation_id == row.id, Reservation.state != "released"))
                if count:
                    raise FundingError("outstanding_reservation")
                row.state = "released"
                return self.allocation_data(row)
            row = session.get(Reservation, item_id)
            owner = session.get(Allocation, row.allocation_id) if row else None
            if owner is None or owner.user_id != user_id:
                raise FundingError("reservation_not_found")
            if seal:
                if row.state == "released":
                    raise FundingError("reservation_released")
                row.state = "sealed"
            else:
                # 실행 경계를 넘은 예약은 시간 경과나 단순 해제 요청으로 재사용하지 않습니다.
                if row.state == "sealed":
                    raise FundingError("execution_reconciliation_required")
                row.state = "released"
            return self.reservation_data(row)

    @staticmethod
    def allocation_data(row):
        return {"allocation_id": str(row.id), "user_id": row.user_id,
                "strategy_id": str(row.strategy_id), "amount": format(row.amount, ".8f"), "state": row.state}

    @staticmethod
    def reservation_data(row):
        return {"order_id": str(row.order_id), "allocation_id": str(row.allocation_id),
                "market": row.market, "budget": format(row.budget, ".8f"), "order_amount": format(row.order_amount, ".8f"),
                "fee_reserve": format(row.fee_reserve, ".8f"), "fee_rate": format(row.fee_rate, ".16f"), "state": row.state}
