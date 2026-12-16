"""전략별 KRW 배정과 주문 전 예약 이력입니다. 실제 거래소 체결 원장과 구분합니다."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column
from tradeflow_asset.database import Base


class FundingAccount(Base):
    __tablename__ = "funding_accounts"
    # 사용자 행 잠금으로 동일 계좌의 배정·예약 변경을 직렬화합니다.
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    credential_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    __table_args__ = (
        CheckConstraint("user_id > 0", name="funding_user_positive"),
        CheckConstraint("credential_id > 0", name="funding_connection_positive"),
    )


class Allocation(Base):
    __tablename__ = "fund_allocations"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("funding_accounts.user_id"), nullable=False)
    strategy_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False, server_default=text("'held'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (
        CheckConstraint("amount >= 10000", name="allocation_minimum"),
        CheckConstraint("state IN ('held', 'released')", name="allocation_state"),
        # 재활성화는 새 배정 ID를 사용하고 이전 해제 재시도가 새 배정에 영향을 주지 않게 합니다.
        Index("uq_fund_allocations_active_strategy", "strategy_id", unique=True, postgresql_where=text("state = 'held'")),
        Index("ix_fund_allocations_user_id", "user_id"),
    )


class Reservation(Base):
    __tablename__ = "fund_reservations"
    order_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    allocation_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("fund_allocations.id"), nullable=False)
    market: Mapped[str] = mapped_column(String(24), nullable=False)
    budget: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    order_amount: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    fee_reserve: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    fee_rate: Mapped[Decimal] = mapped_column(Numeric(28, 16), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False, server_default=text("'reserved'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (
        CheckConstraint("budget > 0 AND order_amount > 0 AND fee_reserve >= 0", name="reservation_amounts"),
        CheckConstraint("order_amount + fee_reserve <= budget", name="reservation_within_budget"),
        CheckConstraint("fee_rate >= 0 AND fee_rate < 1", name="reservation_fee"),
        CheckConstraint("state IN ('reserved', 'sealed', 'released')", name="reservation_state"),
        Index("ix_fund_reservations_allocation_id", "allocation_id"),
    )
