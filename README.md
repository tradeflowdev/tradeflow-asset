# TradeFlow Asset

전역 기준은 [TradeFlow 문서](https://github.com/tradeflowdev/tradeflow-docs), 배포 절차는 [GitOps](https://github.com/tradeflowdev/tradeflow-gitops/blob/main/README.md)를 따릅니다. 아래는 이 서비스의 실제 구현 계약입니다.

## 실전 잔고 조회

GET /assets/live/balances는 Identity RS256 공개키로 Access Token을 검증하고 sub의 본인 잔고만 Trading 내부 API로 조회합니다. 실제 Upbit 키나 Identity DB 접근 권한은 받지 않습니다. 조회 시각·가용/잠금 수량·평균 매수가는 문자열로 반환하고 회원/연결 ID는 공개 응답에서 제외합니다.

401 로그인·409 키 미연결·422 거래소 설정·503 일시/내부 오류를 구분하고 실패를 빈 잔고로 바꾸지 않습니다. 응답은 no-store이며 이 조회 자체로 전략/주문/원장을 변경하지 않습니다. 실제 사용자 화면·새로고침/로그아웃을 검증했습니다.

## Common 의존성 설치

`pyproject.toml`에 Common 0.4.0을 전체 커밋 SHA와 아카이브 SHA-256으로 고정했습니다. 형제 폴더의 Common을 COPY/import하거나 실행 시 다운로드하지 않습니다. 공개 GitHub 저장소의 고정 소스를 빌드 때 설치하므로 PAT·SSH 키·AWS 권한은 필요하지 않습니다.

```bash
# 서비스 저장소에서 Python 3.12 가상환경에 설치합니다.
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python scripts/check-common-install.py
.venv/bin/python -m pip check
```

설치 검사는 Common 버전·고정 URL·SHA-256과 실제 import 경로를 확인합니다. CI와 Docker도 같은 스크립트를 실행합니다. Common을 별도로 editable 설치하거나 PYTHONPATH로 다른 복사본을 우선하면 검사가 실패합니다. 서비스 자체는 위와 같이 editable 설치할 수 있습니다.

```bash
# 기존 서비스와 동일한 방식으로 저장소 하나만 빌드 context로 사용합니다.
docker build -t tradeflow-asset:local .
```

Dockerfile의 pip 설치 단계에서 Common도 이미지 안에 설치합니다. 컨테이너 실행 시 GitHub 연결은 필요하지 않습니다. 새 이미지 빌드만으로 kind에 자동 배포되지는 않습니다. Outbox/Inbox 테이블은 아래 Alembic에 연결됐지만 실제 업무 Worker는 실행하지 않습니다.

Common 업데이트/롤백은 [Common README](https://github.com/tradeflowdev/tradeflow-common/blob/main/README.md)에 따라 검증한 커밋·해시와 검사 스크립트의 기대 버전을 함께 수정하는 서비스 PR로 진행합니다. `main`이나 이동 가능한 태그를 설치 대상으로 바꾸지 않습니다. 이 고정은 Common 소스를 대상으로 하며 모든 간접 의존성·베이스 이미지까지 잠그는 전체 lockfile은 아닙니다.

## 서비스 소유 메시징 스키마 (TF-16)

공통 라이브러리의 테이블을 서비스 Base.metadata에 등록하고 서비스 Alembic에서 관리합니다. outbox_events는 이벤트 원문, outbox_deliveries는 대상별 발행 결과, inbox_events는 소비자별 중복 검증 해시를 저장합니다. 로컬/운영 모두 같은 스키마이며 보존 기간·자동 정리는 아직 추가하지 않았습니다.

모의 DB는 .env, 실전 DB는 .env.live를 선택합니다. 각 DB/계정은 모드와 일치해야 합니다.

    .venv/bin/python -m alembic upgrade head
    TRADEFLOW_ASSET_ENV_FILE=.env.live .venv/bin/python -m alembic upgrade head

현재 kind live DB에는 Chart Migration Job으로 0003까지 적용했습니다(2026-12-17). 모의/운영 전체 DB 적용 완료를 뜻하지 않으며 실제 업무 Worker 시작은 별도 작업입니다. downgrade는 메시징 기록을 삭제하므로 실제 업무 기록이 존재하면 배포 롤백과 별도로 판단합니다. 과거 migration은 Common의 향후 코드 변경에 따라 변하지 않도록 정적 DDL로 보관합니다.

업무 처리에서는 src/tradeflow_asset/messaging.py의 get_messaging_store()를 사용하고 같은 PostgreSQL Connection의 트랜잭션에 업무 변경과 Outbox/Inbox 기록을 함께 넣습니다. 저장소가 임의 commit하지 않습니다. 모드 선택은 메시지 입력이 아니라 프로세스 설정을 따릅니다.

PR CI는 Runner 전용 PostgreSQL의 임시 스키마에서 모의/실전별 upgrade·스키마 일치·중복 upgrade·rollback·downgrade·재적용을 확인합니다. 로컬 검증은 TRADEFLOW_TEST_MIGRATION_DATABASE_URL에 localhost의 postgres 또는 tradeflow_migration_test DB를 명시하고 tests/test_messaging_migrations.py를 실행합니다. 고유 테스트 스키마만 생성/삭제하며 기존 서비스 DB/public은 변경하지 않습니다.

## 실전 KRW 투자금 배정·예약 (TF-18)

배정금에 매수 수수료를 포함합니다(사용자 확정). UI는 후속 작업입니다. 계좌 조회를 현금 원장으로 덮어쓰거나 기존 보유 코인을 신규 전략에 배정하지 않습니다. 전략 활성화/소유권 조정은 신뢰된 Strategy 호출자가 검증해야 하며 이번 내부 API가 실제 전략을 생성하거나 활성화하지 않습니다.

| 내부 POST 경로 | 호출 권한 | 입력 |
| --- | --- | --- |
| /internal/funding/allocations | Strategy 배정용 | user_id, allocation_id(UUID), strategy_id(UUID), amount(문자열) |
| /internal/funding/allocations/{id}/release | Strategy 배정용 | user_id |
| /internal/funding/reservations | Trading 예약용 | user_id, allocation_id, order_id(UUID), market(KRW-*), budget(문자열) |
| /internal/funding/reservations/{id}/seal | Trading 예약용 | user_id |
| /internal/funding/reservations/{id}/release | Trading 예약용 | user_id |

모두 X-Service-Token을 요구하며 사용자 JWT·기존 Asset→Trading 조회 토큰은 쓰기 권한이 없습니다. live 모드에서만 제공하고 Swagger 비노출·응답 no-store·입력 오류 원문 비노출을 사용합니다. 성공200, 인증401, 잘못된 입력422, 업무 충돌409, 설정/거래소/DB 장애503입니다.

### 처리와 구현 선택

- 서비스 소유 funding_accounts / fund_allocations / fund_reservations를 Alembic0003으로 생성합니다. 기존 모의 원화 계좌·입출금·Outbox/Inbox를 변경하지 않습니다.
- 같은 계좌 행 잠금 안에서 새 Trading 조회를 수행하고 배정 합계가 거래소 가용 KRW를 넘지 않게 합니다. 네트워크 대기는 FastAPI 작업 스레드에 격리하며 기존 HTTP 타임아웃을 유지합니다.
- 최소 배정금10000원은 SRS FR-017 기준입니다. 한 전략에 활성 배정 하나만 허용하고 재활성화는 새 배정 ID를 사용해 과거 해제 재시도가 새 배정을 건드리지 않게 합니다. 동일 요청 ID/본문은 기존 상태를 반환하며 다른 본문은 충돌입니다.
- 예약 예산은 배정금에서 미해제 예약을 뺀 범위로 제한합니다. Trading의 GET /v1/orders/chance 결과에서 실제 계정 수수료율과 최소·최대 주문금액을 가져옵니다. 고정 수수료율을 기본값으로 넣지 않습니다.
- 주문금은 budget/(1+fee_rate)를 1원 단위 내림, 수수료 예약금은 소수8자리 올림합니다. 이는 에이전트 구현 선택이며 항상 주문금+수수료예약금 <= budget입니다. 예시 수수료율0.0005·예산10000원에서는 주문금9995원·수수료예약4.9975원입니다. 예시 요율은 운영 기본값이 아닙니다.
- 회원/연결/잠금 이후 조회 시각을 대조합니다. 연결 변경·잔고 감소·잘못된 응답은 차단합니다. 키 교체 후 자동 연결 재배정은 하지 않으며 정합성 복구 기능에서 별도 처리합니다.

### 해제와 실행 경계

배정 상태는 held/released, 예약은 reserved/sealed/released입니다. 미해제 예약이 있으면 배정을 해제하지 않습니다. reserved만 일반 해제할 수 있고 sealed는 시간 경과나 일반 해제로 풀지 않습니다. 실패/응답 유실 뒤에는 같은 요청 ID로 기존 상태를 대조하며 새 주문 ID로 우회하지 않습니다. 이력은 삭제하지 않습니다.

seal은 향후 외부 실행 전에 자금 재사용을 금지하는 영속 경계입니다. 실제 Upbit 실행 권한·멀티 replica fencing·정확히 한 번 실행을 보장하지 않습니다. 외부 실행기는 별도의 주문 상태/identifier/실행 권한 및 재검증이 필요하며 이번에는 실제 주문을 전송하지 않습니다.

정산 전에는 배정 합계와 최신 가용 잔고를 보수적으로 비교하므로 거래소 잠금·외부 출금·미정산 체결로 가용 금액이 줄면 신규 예약이 차단될 수 있습니다. 이를 자동 차액 보충/예약 해제로 해결하지 않습니다. 매도 수량 예약·체결 정산·sealed 복구·Strategy 활성화·SQS Worker는 후속 기능이며 이 API만으로 주문 실행을 시작하지 않습니다.

검증은 tests/test_funding.py의 실제 PostgreSQL 임시 스키마와 tests/test_funding_routes.py의 서비스 권한 경계를 사용합니다. 금액/키/원본 응답을 로그에 남기지 않습니다.
