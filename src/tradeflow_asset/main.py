"""Asset 서비스의 HTTP API 진입점입니다."""

from fastapi import FastAPI

from tradeflow_asset.balance_routes import router as balance_router
from tradeflow_asset.funding_routes import router as funding_router


# Uvicorn이 불러와 실행할 앱입니다. 제목과 버전은 API 문서에도 표시됩니다.
app = FastAPI(
    title="TradeFlow Asset API",
    version="0.1.0",
)

# 사용자 인증을 통과한 본인 계좌의 조회 API를 연결합니다.
app.include_router(balance_router)
# 내부 자금 변경은 사용자 JWT와 구분한 서비스 권한으로만 제공합니다.
app.include_router(funding_router)


# HTTP 요청을 처리할 수 있는지 확인하는 생존 상태 검사입니다.
# 외부 시스템 장애로 앱을 불필요하게 재시작하지 않도록 DB는 검사하지 않습니다.
@app.get("/health/live", tags=["health"], summary="서비스 생존 상태 확인")
async def health_live() -> dict[str, str]:
    return {"status": "ok"}
