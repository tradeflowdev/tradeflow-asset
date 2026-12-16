"""Strategy 배정 권한과 Trading 예약 권한을 분리한 실전 내부 API입니다."""

from hmac import compare_digest
from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from tradeflow_asset.config import get_settings
from tradeflow_asset.funding_contracts import AllocationRequest, FundingRequest, ReservationRequest
from tradeflow_asset.trading_client import TradingBalanceError

HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


class FundingRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def safe(request):
            # 검증 실패에도 요청 원문·인증값을 응답에 재노출하지 않습니다.
            try:
                response = await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, headers=HEADERS, content={"error": {"code": "invalid_request"}})
            except HTTPException as error:
                error.headers = dict(error.headers or {}) | HEADERS
                raise
            response.headers.update(HEADERS)
            return response
        return safe


def authorize(role):
    def check(request: Request):
        settings = get_settings()
        tokens = [settings.funding_strategy_token, settings.funding_trading_token, settings.trading_service_token]
        expected = tokens[0 if role == "strategy" else 1]
        # 쓰기 권한 두 개와 기존 조회 권한을 혼용하지 않으며 미설정/동일 토큰은 차단합니다.
        if (settings.mode != "live" or any(t is None for t in tokens)
                or len({t.get_secret_value() for t in tokens}) != 3
                or any(any(c.isspace() for c in t.get_secret_value()) for t in tokens)):
            raise HTTPException(503, "자금 서비스 인증 설정이 준비되지 않았습니다.")
        supplied = request.headers.get("X-Service-Token", "")
        if not compare_digest(supplied.encode(), expected.get_secret_value().encode()):
            raise HTTPException(401, "내부 서비스 인증에 실패했습니다.")
    return check


strategy_access, trading_access = authorize("strategy"), authorize("trading")
router = APIRouter(prefix="/internal/funding", include_in_schema=False, route_class=FundingRoute)


def get_service():
    # 인증된 요청 뒤에만 DB 모듈과 업무 서비스를 준비합니다.
    from tradeflow_asset.database import SessionLocal
    from tradeflow_asset.funding_service import FundingService
    return FundingService(SessionLocal)


async def execute(method, *args, **kwargs):
    from sqlalchemy.exc import SQLAlchemyError
    from tradeflow_asset.funding_contracts import FundingError
    try:
        # 동기 DB와 네트워크 대기는 FastAPI 이벤트 루프와 분리합니다.
        data = await run_in_threadpool(method, *args, **kwargs)
    except FundingError as error:
        return JSONResponse(status_code=409, headers=HEADERS, content={"error": {"code": error.code}})
    except TradingBalanceError:
        return JSONResponse(status_code=503, headers=HEADERS, content={"error": {"code": "exchange_unavailable"}})
    except SQLAlchemyError:
        # DB 오류/commit 응답 유실은 성공으로 바꾸지 않습니다. 같은 요청 ID로 재확인합니다.
        return JSONResponse(status_code=503, headers=HEADERS, content={"error": {"code": "funding_unavailable"}})
    return JSONResponse(content=data, headers=HEADERS)


@router.post("/allocations", dependencies=[Depends(strategy_access)])
async def allocate(body: AllocationRequest, service=Depends(get_service)):
    return await execute(service.allocate, body)


@router.post("/allocations/{allocation_id}/release", dependencies=[Depends(strategy_access)])
async def release_allocation(allocation_id: UUID, body: FundingRequest, service=Depends(get_service)):
    return await execute(service.transition, body.user_id, allocation_id, allocation=True)


@router.post("/reservations", dependencies=[Depends(trading_access)])
async def reserve(body: ReservationRequest, service=Depends(get_service)):
    return await execute(service.reserve, body)


@router.post("/reservations/{order_id}/seal", dependencies=[Depends(trading_access)])
async def seal(order_id: UUID, body: FundingRequest, service=Depends(get_service)):
    # 실행 경계 진입 전에 영속 봉인합니다. 이것만으로 외부 주문 실행 권한을 부여하지 않습니다.
    return await execute(service.transition, body.user_id, order_id, seal=True)


@router.post("/reservations/{order_id}/release", dependencies=[Depends(trading_access)])
async def release_reservation(order_id: UUID, body: FundingRequest, service=Depends(get_service)):
    return await execute(service.transition, body.user_id, order_id)
