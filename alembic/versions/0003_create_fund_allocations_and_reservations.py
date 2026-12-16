"""실전 전략 투자금 배정과 주문 전 자금 예약 이력을 생성합니다.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17 01:30:43.041136
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa



# 현재 변경 이력과 직전 이력을 연결해 마이그레이션 적용 순서를 정합니다.
revision: str = '0003'
down_revision: str | Sequence[str] | None = '0002'

# 분기 이름과 추가 의존 이력은 필요한 경우 Alembic이 채웁니다.
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """이 버전의 DB 구조 변경을 적용합니다."""
    # 계좌 → 전략 배정 → 주문 예약 순서로 같은 서비스 DB에 생성합니다.
    op.create_table('funding_accounts',
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('credential_id', sa.BigInteger(), nullable=False),
    sa.CheckConstraint('credential_id > 0', name=op.f('ck_funding_accounts_funding_connection_positive')),
    sa.CheckConstraint('user_id > 0', name=op.f('ck_funding_accounts_funding_user_positive')),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_funding_accounts'))
    )
    op.create_table('fund_allocations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('strategy_id', sa.Uuid(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=28, scale=8), nullable=False),
    sa.Column('state', sa.String(length=12), server_default=sa.text("'held'"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("state IN ('held', 'released')", name=op.f('ck_fund_allocations_allocation_state')),
    sa.CheckConstraint('amount >= 10000', name=op.f('ck_fund_allocations_allocation_minimum')),
    sa.ForeignKeyConstraint(['user_id'], ['funding_accounts.user_id'], name=op.f('fk_fund_allocations_user_id_funding_accounts')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fund_allocations'))
    )
    op.create_index('ix_fund_allocations_user_id', 'fund_allocations', ['user_id'], unique=False)
    op.create_index('uq_fund_allocations_active_strategy', 'fund_allocations', ['strategy_id'], unique=True, postgresql_where=sa.text("state = 'held'"))
    op.create_table('fund_reservations',
    sa.Column('order_id', sa.Uuid(), nullable=False),
    sa.Column('allocation_id', sa.Uuid(), nullable=False),
    sa.Column('market', sa.String(length=24), nullable=False),
    sa.Column('budget', sa.Numeric(precision=28, scale=8), nullable=False),
    sa.Column('order_amount', sa.Numeric(precision=28, scale=8), nullable=False),
    sa.Column('fee_reserve', sa.Numeric(precision=28, scale=8), nullable=False),
    sa.Column('fee_rate', sa.Numeric(precision=28, scale=16), nullable=False),
    sa.Column('state', sa.String(length=12), server_default=sa.text("'reserved'"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("state IN ('reserved', 'sealed', 'released')", name=op.f('ck_fund_reservations_reservation_state')),
    sa.CheckConstraint('budget > 0 AND order_amount > 0 AND fee_reserve >= 0', name=op.f('ck_fund_reservations_reservation_amounts')),
    sa.CheckConstraint('fee_rate >= 0 AND fee_rate < 1', name=op.f('ck_fund_reservations_reservation_fee')),
    sa.CheckConstraint('order_amount + fee_reserve <= budget', name=op.f('ck_fund_reservations_reservation_within_budget')),
    sa.ForeignKeyConstraint(['allocation_id'], ['fund_allocations.id'], name=op.f('fk_fund_reservations_allocation_id_fund_allocations')),
    sa.PrimaryKeyConstraint('order_id', name=op.f('pk_fund_reservations'))
    )
    op.create_index('ix_fund_reservations_allocation_id', 'fund_reservations', ['allocation_id'], unique=False)


def downgrade() -> None:
    """이 버전의 DB 구조 변경을 되돌립니다."""
    # 명시적 downgrade는 예약/배정 이력을 삭제합니다. 기존 원화 계좌·입출금은 보존합니다.
    op.drop_index('ix_fund_reservations_allocation_id', table_name='fund_reservations')
    op.drop_table('fund_reservations')
    op.drop_index('uq_fund_allocations_active_strategy', table_name='fund_allocations', postgresql_where=sa.text("state = 'held'"))
    op.drop_index('ix_fund_allocations_user_id', table_name='fund_allocations')
    op.drop_table('fund_allocations')
    op.drop_table('funding_accounts')
