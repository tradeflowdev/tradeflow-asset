"""Identity Access Token을 공개키로 검증하고 로그인한 회원 ID를 구합니다."""

from functools import lru_cache
from pathlib import Path
import re

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import HTTPException, Request
import jwt

from tradeflow_asset.config import get_settings


@lru_cache(maxsize=1)
def load_public_key(path: Path) -> RSAPublicKey:
    """2048비트 이상 RSA 공개키만 허용합니다. 키 파일 교체 시 프로세스를 재시작합니다."""
    key = serialization.load_pem_public_key(path.read_bytes())
    if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
        raise ValueError("RSA 공개키가 필요합니다.")
    return key


def current_user_id(request: Request) -> int:
    """서명·만료·발급자·대상·토큰 용도를 검증하며 쿠키나 임의 회원 ID는 사용하지 않습니다."""
    denied = HTTPException(
        401, "유효하지 않거나 만료된 Access Token입니다.",
        headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
    )
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or any(char.isspace() for char in token):
        raise denied
    settings = get_settings()
    try:
        if settings.jwt_public_key_path is None:
            raise ValueError("공개키 설정 없음")
        public_key = load_public_key(settings.jwt_public_key_path)
    except (OSError, ValueError):
        raise HTTPException(503, "로그인 검증 설정을 준비할 수 없습니다.", headers={"Cache-Control": "no-store"}) from None
    try:
        # 토큰이 요청하는 alg 대신 RS256을 고정하며 Identity의 Access Token 계약을 유지합니다.
        decoded = jwt.decode_complete(
            token, public_key, algorithms=["RS256"],
            issuer=settings.jwt_issuer, audience=settings.jwt_audience,
            options={"require": ["sub", "iat", "exp", "iss", "aud", "jti", "token_type"], "strict_aud": True},
        )
        payload = decoded["payload"]
        subject = payload["sub"]
        if (
            decoded["header"].get("typ") != "at+jwt" or payload["token_type"] != "access"
            or not isinstance(subject, str) or re.fullmatch(r"[1-9][0-9]*", subject) is None
            or type(payload["iat"]) is not int or type(payload["exp"]) is not int
            or payload["exp"] <= payload["iat"]
            or not isinstance(payload["jti"], str) or not payload["jti"]
        ):
            raise denied
        return int(subject)
    except (jwt.InvalidTokenError, ValueError):
        # 토큰이나 JWT 라이브러리의 원문 오류를 응답에 포함하지 않습니다.
        raise denied from None
