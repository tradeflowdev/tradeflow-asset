"""Asset의 모의·실전 실행 설정과 DB 접속 정보를 읽습니다."""

from functools import lru_cache
from os import getenv
from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    """실행 모드에 맞는 전용 DB와 계정만 사용하도록 검사합니다."""

    model_config = SettingsConfigDict(
        env_prefix="TRADEFLOW_ASSET_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    # 기본 실행은 모의투자입니다. 실전은 별도 환경 파일이나 컨테이너 설정으로 지정합니다.
    mode: Literal["paper", "live"] = "paper"
    database_url: SecretStr = Field(min_length=1)

    # 실제 거래소 키 대신 실전 Trading의 내부 잔고 조회 API를 사용합니다.
    trading_base_url: AnyHttpUrl = "http://trading-live:8000"
    trading_service_token: SecretStr | None = Field(default=None, min_length=1)

    # Strategy 배정 API와 Trading 예약 API의 쓰기 인증값은 조회용과 분리합니다.
    funding_strategy_token: SecretStr | None = Field(default=None, min_length=1)
    funding_trading_token: SecretStr | None = Field(default=None, min_length=1)

    # Identity가 발급한 Access Token은 공개키로만 검증합니다. 파일 공급 전에는 인증을 차단합니다.
    jwt_public_key_path: Path | None = None
    jwt_issuer: str = Field(default="tradeflow-identity", min_length=1)
    jwt_audience: str = Field(default="tradeflow-api", min_length=1)

    @model_validator(mode="after")
    def validate_database_mode(self) -> "Settings":
        """모의 프로세스가 실전 DB에 잘못 연결되는 설정을 거절합니다."""
        try:
            url = make_url(self.database_url.get_secret_value())
        except ArgumentError:
            raise ValueError("DB 접속 주소 형식이 올바르지 않습니다.") from None
        expected = f"tradeflow_asset_{self.mode}"
        if url.username != expected or url.database != expected:
            raise ValueError(f"{self.mode} 모드는 DB명과 계정명이 모두 {expected}여야 합니다.")
        return self


# 호스트에서는 .env가 기본이며, 실전 확인 시 TRADEFLOW_ASSET_ENV_FILE=.env.live를 지정합니다.
@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(_env_file=getenv("TRADEFLOW_ASSET_ENV_FILE", ".env"))
