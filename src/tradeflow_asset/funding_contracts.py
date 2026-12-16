"""내부 자금 API의 금액·소유자 계약입니다. UI나 사용자 JWT의 직접 변경 경로가 아닙니다."""

from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator

class FundingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    user_id: int = Field(gt=0, strict=True)

class AllocationRequest(FundingRequest):
    allocation_id: UUID
    strategy_id: UUID
    amount: Decimal = Field(ge=10000, max_digits=28, decimal_places=8, allow_inf_nan=False)

    @field_validator("amount", mode="before")
    @classmethod
    def amount_string(cls, value):
        if not isinstance(value, str) or value.strip() != value:
            raise ValueError("금액 문자열이 필요합니다.")
        return value

class ReservationRequest(FundingRequest):
    allocation_id: UUID
    order_id: UUID
    market: str = Field(pattern=r"^KRW-[A-Z0-9]{1,20}$")
    budget: Decimal = Field(gt=0, max_digits=28, decimal_places=8, allow_inf_nan=False)

    @field_validator("budget", mode="before")
    @classmethod
    def amount_string(cls, value):
        if not isinstance(value, str) or value.strip() != value:
            raise ValueError("금액 문자열이 필요합니다.")
        return value


class FundingError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__("자금 요청을 완료할 수 없습니다.")
