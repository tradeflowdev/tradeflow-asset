"""Asset이 실전 Trading에서 키 없이 거래소 잔고를 받는 내부 클라이언트입니다."""

from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from tradeflow_asset.config import Settings


class ExchangeBalance(BaseModel):
    """거래소 잔고를 읽는 계약이며 Asset의 전략 배정·예약금 모델과 구분합니다."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    currency: str = Field(min_length=1, strict=True)
    balance: Decimal = Field(ge=0, allow_inf_nan=False)
    locked: Decimal = Field(ge=0, allow_inf_nan=False)
    avg_buy_price: Decimal = Field(ge=0, allow_inf_nan=False)
    avg_buy_price_modified: bool = Field(strict=True)
    unit_currency: str = Field(min_length=1, strict=True)

    @field_validator("balance", "locked", "avg_buy_price", mode="before")
    @classmethod
    def require_amount_string(cls, value: object) -> object:
        # 내부 JSON도 float로 변환하지 않고 원래 금액 문자열만 받아 정밀도를 보존합니다.
        if not isinstance(value, str) or not value or value.strip() != value:
            raise ValueError("금액 문자열이 필요합니다.")
        return value


class BalanceSnapshot(BaseModel):
    """회원과 연결 번호를 대조할 수 있는 잔고 응답이며 추가 키 필드는 허용하지 않습니다."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    user_id: int = Field(gt=0, strict=True)
    credential_id: int = Field(gt=0, strict=True)
    fetched_at: AwareDatetime
    balances: tuple[ExchangeBalance, ...]

    @field_validator("balances")
    @classmethod
    def reject_duplicate_assets(cls, value: tuple[ExchangeBalance, ...]) -> tuple[ExchangeBalance, ...]:
        if len({item.currency for item in value}) != len(value):
            raise ValueError("중복 자산 응답입니다.")
        return value


class TradingBalanceError(Exception):
    """외부 요청·응답 원문 대신 오류 발생 경계와 종류만 보관합니다."""

    def __init__(self, source: Literal["trading", "identity", "upbit"], kind: str) -> None:
        self.source = source
        self.kind = kind
        super().__init__("실전 잔고를 조회할 수 없습니다. 연결 상태를 확인해 주세요.")


class TradingClient:
    """실전 Asset만 Trading에 접근하며 Identity 주소나 Upbit 키를 받지 않습니다."""

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if settings.mode != "live" or settings.trading_service_token is None:
            raise TradingBalanceError("trading", "configuration")
        self._token = settings.trading_service_token
        if any(char.isspace() for char in self._token.get_secret_value()):
            raise TradingBalanceError("trading", "configuration")
        parts = urlsplit(str(settings.trading_base_url))
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment or parts.path not in {"", "/"}:
            raise TradingBalanceError("trading", "configuration")
        # 기존 클라이언트와 같이 HTTPX 기본 타임아웃을 사용하고 리다이렉트·환경 프록시는 차단합니다.
        self._http = httpx.AsyncClient(
            base_url=str(settings.trading_base_url), transport=transport,
            follow_redirects=False, trust_env=False,
        )

    async def __aenter__(self) -> "TradingClient":
        await self._http.__aenter__()
        return self

    async def __aexit__(self, *args) -> None:
        await self._http.__aexit__(*args)

    async def get_balances(self, user_id: int) -> BalanceSnapshot:
        """호출자는 로그인 검증으로 얻은 회원 ID를 전달해야 합니다."""
        if type(user_id) is not int or user_id <= 0:
            raise ValueError("회원 ID는 양의 정수여야 합니다.")
        try:
            response = await self._http.get(
                f"/internal/accounts/upbit/{user_id}/balances",
                headers={"X-Service-Token": self._token.get_secret_value(), "Cache-Control": "no-store"},
            )
        except httpx.RequestError:
            raise TradingBalanceError("trading", "network") from None
        if response.status_code != 200:
            raise self._response_error(response)
        try:
            snapshot = BalanceSnapshot.model_validate(response.json())
        except ValueError:
            raise TradingBalanceError("trading", "invalid_response") from None
        if snapshot.user_id != user_id:
            raise TradingBalanceError("trading", "invalid_response")
        return snapshot

    @staticmethod
    def _response_error(response: httpx.Response) -> TradingBalanceError:
        """상태 코드·source·kind의 알려진 조합만 인정하고 원본 message는 사용하지 않습니다."""
        if response.status_code in {401, 403}:
            return TradingBalanceError("trading", "service_auth")
        try:
            body = response.json()
            error = body.get("error") if isinstance(body, dict) else None
            source = error.get("source") if isinstance(error, dict) else None
            kind = error.get("kind") if isinstance(error, dict) else None
        except ValueError:
            source, kind = None, None
        allowed = {
            (404, "identity"): {"not_connected"},
            (503, "identity"): {"configuration", "service_auth", "network", "unavailable", "invalid_response"},
            (422, "upbit"): {"key_expired", "authentication", "permission", "ip_restricted"},
            (503, "upbit"): {"network", "rate_limited", "unavailable", "request_rejected", "invalid_response"},
        }
        if isinstance(source, str) and isinstance(kind, str) and kind in allowed.get((response.status_code, source), set()):
            return TradingBalanceError(source, kind)
        return TradingBalanceError("trading", "unavailable")

    async def get_order_terms(self, user_id: int, market: str) -> "OrderTerms":
        # 주문 조건도 키 없이 Trading에서 조회하고 요청 대상과 결과를 대조합니다.
        try:
            response = await self._http.get(
                f"/internal/accounts/upbit/{user_id}/order-terms/{market}",
                headers={"X-Service-Token": self._token.get_secret_value(), "Cache-Control": "no-store"},
            )
        except httpx.RequestError:
            raise TradingBalanceError("trading", "network") from None
        if response.status_code != 200:
            raise self._response_error(response)
        try:
            result = OrderTerms.model_validate(response.json())
            if result.user_id != user_id or result.market != market:
                raise ValueError()
            return result
        except ValueError:
            raise TradingBalanceError("trading", "invalid_response") from None


class OrderTerms(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    user_id: int = Field(gt=0, strict=True)
    credential_id: int = Field(gt=0, strict=True)
    fetched_at: AwareDatetime
    market: str = Field(pattern=r"^KRW-[A-Z0-9]{1,20}$")
    fee_rate: Decimal = Field(ge=0, lt=1, allow_inf_nan=False, max_digits=28, decimal_places=16)
    min_total: Decimal = Field(gt=0, allow_inf_nan=False)
    max_total: Decimal = Field(gt=0, allow_inf_nan=False)
    available: Decimal = Field(ge=0, allow_inf_nan=False)
    _strings = field_validator("fee_rate", "min_total", "max_total", "available", mode="before")(
        ExchangeBalance.require_amount_string.__func__
    )
