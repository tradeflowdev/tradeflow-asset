"""로그인한 사용자의 실전 거래소 잔고를 제공하는 공개 조회 API입니다."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from tradeflow_asset.auth import current_user_id
from tradeflow_asset.config import get_settings
from tradeflow_asset.trading_client import TradingClient, TradingBalanceError


class BalanceRoute(APIRoute):
    """잔고·인증 오류가 브라우저나 중간 캐시에 남지 않도록 응답 전체에 적용합니다."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handler(request)
            except HTTPException as error:
                error.headers = dict(error.headers or {}) | {"Cache-Control": "no-store", "Pragma": "no-cache"}
                raise
            response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
            return response
        return handle


router = APIRouter(prefix="/assets/live", tags=["balances"], route_class=BalanceRoute)


@router.get("/balances")
async def live_balances(user_id: Annotated[int, Depends(current_user_id)]) -> JSONResponse:
    """로그인 토큰의 회원만 조회하며 브라우저가 보낸 user_id는 사용하지 않습니다."""
    settings = get_settings()
    if settings.mode != "live":
        raise HTTPException(503, "실전 잔고 조회는 실전 서비스에서만 제공됩니다.")
    try:
        async with TradingClient(settings) as trading:
            snapshot = await trading.get_balances(user_id)
    except TradingBalanceError as error:
        # 서비스 인증 실패는 로그인 만료와 구분합니다. 사용자에게 내부 구성은 노출하지 않습니다.
        status, code, message = 503, "balance_unavailable", "잔고를 조회할 수 없습니다. 잠시 후 다시 시도해 주세요."
        if error.source == "identity" and error.kind == "not_connected":
            status, code, message = 409, "upbit_not_connected", "설정에서 Upbit API Key를 등록해 주세요."
        elif error.source == "upbit" and error.kind in {"key_expired", "authentication", "permission", "ip_restricted"}:
            status, code, message = 422, "upbit_connection_error", "Upbit API Key와 권한·허용 IP 설정을 확인해 주세요."
        return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})
    # 내부 회원·연결 번호와 서비스 인증값은 사용자 응답에서 제외합니다.
    data = snapshot.model_dump(mode="json")
    return JSONResponse(content={"fetched_at": data["fetched_at"], "balances": data["balances"]})
