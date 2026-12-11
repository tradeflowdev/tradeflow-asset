"""회원별 원화 계좌와 입출금 이력을 생성합니다.

Revision ID: 0001
Revises: 없음
"""

from alembic import op
import sqlalchemy as sa


# Asset DB의 첫 번째 마이그레이션입니다.
revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """초기 잔고 0원인 계좌와 입출금 이력 저장 구조를 만듭니다."""

    op.create_table(
        "accounts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("cash_balance", sa.Numeric(28, 8), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("cash_balance >= 0", name=op.f("ck_accounts_nonnegative_cash_balance")),
        sa.CheckConstraint("user_id > 0", name=op.f("ck_accounts_positive_user_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounts")),
        sa.UniqueConstraint("user_id", name=op.f("uq_accounts_user_id")),
    )

    # 입출금은 같은 계좌·요청 키로 중복 기록되지 않도록 합니다.
    op.create_table(
        "cash_transfers",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("amount", sa.Numeric(28, 8), nullable=False),
        sa.Column("balance_after", sa.Numeric(28, 8), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('deposit', 'withdraw')", name=op.f("ck_cash_transfers_valid_transfer_kind")),
        sa.CheckConstraint("amount > 0", name=op.f("ck_cash_transfers_positive_transfer_amount")),
        sa.CheckConstraint("balance_after >= 0", name=op.f("ck_cash_transfers_nonnegative_balance_after")),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], name=op.f("fk_cash_transfers_account_id_accounts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cash_transfers")),
        sa.UniqueConstraint("account_id", "idempotency_key", name=op.f("uq_cash_transfers_account_id_idempotency_key")),
    )
    op.create_index(op.f("ix_cash_transfers_account_id"), "cash_transfers", ["account_id"])


def downgrade() -> None:
    """외래키를 참조하는 입출금 이력부터 제거합니다."""

    op.drop_index(op.f("ix_cash_transfers_account_id"), table_name="cash_transfers")
    op.drop_table("cash_transfers")
    op.drop_table("accounts")
