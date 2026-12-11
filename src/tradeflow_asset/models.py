"""Asset가 관리할 원화 계좌와 입출금 이력입니다. FR-031의 모의계좌부터 사용합니다."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from tradeflow_asset.database import Base


class Account(Base):
    """회원별 원화 잔고입니다. 모의와 실전은 각각의 Asset DB에 저장합니다."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)

    # Identity의 회원 ID만 기록하고 다른 서비스 DB에 외래키를 걸지 않습니다.
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)

    # 신규 모의계좌는 0원입니다. 금액은 float 대신 Decimal로 계산합니다.
    cash_balance: Mapped[Decimal] = mapped_column(
        Numeric(28, 8), nullable=False, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("user_id > 0", name="positive_user_id"),
        CheckConstraint("cash_balance >= 0", name="nonnegative_cash_balance"),
    )


class CashTransfer(Base):
    """입금·출금 금액과 처리 후 잔고를 기록합니다. 전체 초기화로 지우지 않습니다."""

    __tablename__ = "cash_transfers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # 계좌와 이력은 같은 Asset DB에 있으므로 외래키로 연결합니다.
    account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("accounts.id"), nullable=False, index=True
    )

    # 금액은 양수로 저장하고 deposit·withdraw로 입출금 방향을 구분합니다.
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)

    # 같은 요청을 재전송해도 해당 계좌에 한 번만 기록하기 위한 키입니다.
    idempotency_key: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("kind IN ('deposit', 'withdraw')", name="valid_transfer_kind"),
        CheckConstraint("amount > 0", name="positive_transfer_amount"),
        CheckConstraint("balance_after >= 0", name="nonnegative_balance_after"),
        UniqueConstraint("account_id", "idempotency_key"),
    )
