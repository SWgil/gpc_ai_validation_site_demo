"""5단계: 검출 결과 옆에 싣는 "출처 정보(C2PA)" 확인의 규칙.

실제 검증은 app/c2pa_check.py의 C2paVerifier가 한다. 여기에는 C2PA 라이브러리에 기대지 않는
정의만 두어, 검증을 끈 서버는 라이브러리를 불러오지 않고, 테스트에서는 가짜 구현을 끼워 쓸 수 있게 한다.
"""
from __future__ import annotations

import logging
from typing import Protocol

from .logs import log_event

logger = logging.getLogger("watermark.c2pa")

# 응답의 c2pa.status에 나가는 값
NONE = "none"  # C2PA 정보가 없다
INVALID = "invalid"  # 있지만 검증에 실패했다 (서명 뒤에 내용이 바뀜, 서명이 맞지 않음, 인증서 만료 등)
VALID = "valid"  # 서명과 내용은 맞지만, 서명한 인증서가 신뢰 목록에 없다
TRUSTED = "trusted"  # 서명과 내용이 맞고, 서명한 인증서가 신뢰 목록에 있는 발급자에게서 나왔다
UNAVAILABLE = "unavailable"  # 확인 자체를 하지 못했다


class C2paChecker(Protocol):
    def check(self, data: bytes) -> dict:
        """파일 내용을 받아 응답의 "c2pa" 자리에 들어갈 dict를 돌려준다."""


def checked(checker: C2paChecker | None, data: bytes) -> dict | None:
    """검출 경로가 부르는 입구. 검증기가 없으면 None이고, 그때는 응답에 "c2pa" 자리를 만들지 않는다.

    C2PA 확인이 실패해도 워터마크 검출 결과는 그대로 나가야 한다. 그래서 여기서 모든 예외를 잡는다.
    """
    if checker is None:
        return None
    try:
        return checker.check(data)
    except Exception as error:  # noqa: BLE001 - 남이 만든 파일을 파서에 넣는 자리라 무엇이든 날 수 있다
        log_event(
            logger, logging.WARNING, "c2pa_failed", "C2PA 확인 중 오류가 났습니다", error=type(error).__name__
        )
        return {"status": UNAVAILABLE}
