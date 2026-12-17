"""3단계: 호출 제한.

두 가지를 둔다. 막는 대상이 다르다.

1. IP별 분당 제한 (RateLimiter). 한 사람이 서비스를 독차지하지 못하게 한다.
   인스턴스의 메모리에 세기 때문에 인스턴스마다 따로 센다. 실제 상한은 "설정값 x 인스턴스 수"이고,
   인스턴스가 내려가면 기록도 사라진다. 대신 비용이 들지 않고 느려지지 않는다.
2. 하루 전체 상한 (DailyQuota). 업로드 주소가 무한정 발급되어 버킷에 파일이 쌓이는 것을 막는다.
   Firestore 문서 하나에 세기 때문에 인스턴스가 몇 개든 같은 숫자를 본다. 요금의 상한을 정하는 쪽이다.
   6단계부터는 삽입(/v1/embed)도 같은 방식으로 센다. 키 없이 누구나 넣을 수 있게 열었기 때문이다.
   Firestore가 없는 구성(업로드 흐름을 켜지 않은 서버)에서는 MemoryDailyQuota가 인스턴스의 메모리에 센다.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Protocol

from fastapi import Request


class RateLimiter:
    """고정 창(fixed window) 방식: 키마다 "창이 시작된 시각"과 "그 창에서 받은 횟수"를 기억한다."""

    def __init__(
        self,
        limit: int,
        window_seconds: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ):
        self.limit = limit
        self.window_seconds = window_seconds
        self._clock = clock
        self._max_keys = max_keys
        self._windows: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()  # 요청은 여러 스레드에서 처리된다

    def check(self, key: str) -> int:
        """요청 하나를 센다. 받아도 되면 0, 한도를 넘었으면 몇 초 뒤에 다시 오라고 할지를 돌려준다."""
        if self.limit <= 0:
            return 0
        now = self._clock()
        with self._lock:
            started, count = self._windows.get(key, (now, 0))
            if now - started >= self.window_seconds:
                started, count = now, 0
            if count >= self.limit:
                return max(1, int(started + self.window_seconds - now + 0.999))
            if key not in self._windows and len(self._windows) >= self._max_keys:
                self._forget_expired(now)
            self._windows[key] = (started, count + 1)
            return 0

    def _forget_expired(self, now: float) -> None:
        # 주소를 바꿔 가며 보내는 요청으로 기록이 끝없이 늘어 메모리가 차는 것을 막는다.
        alive = {k: v for k, v in self._windows.items() if now - v[0] < self.window_seconds}
        self._windows = alive if len(alive) < self._max_keys else {}


class DailyQuota(Protocol):
    def consume(self, name: str, day: str, limit: int) -> bool:
        """`day`(YYYY-MM-DD)의 `name` 사용량을 하나 늘린다. 이미 `limit`에 닿았으면 늘리지 않고 False."""


class MemoryDailyQuota:
    """하루 사용량을 이 프로세스의 메모리에 센다. Firestore 없이 뜬 서버가 삽입의 하루 상한을 지킬 때 쓴다.

    분당 제한처럼 인스턴스마다 따로 세고, 인스턴스가 내려가면 기록도 사라진다.
    인스턴스가 여러 개여도 같은 숫자를 보게 하려면 FirestoreDailyQuota(app/gcp.py)를 쓴다.
    """

    def __init__(self):
        self._counts: dict[tuple[str, str], int] = {}
        self._lock = threading.Lock()  # 요청은 여러 스레드에서 처리된다

    def consume(self, name: str, day: str, limit: int) -> bool:
        with self._lock:
            if any(remembered != day for _, remembered in self._counts):
                # 날짜가 바뀌었다. 지난 날의 기록은 다시 볼 일이 없다.
                self._counts = {key: count for key, count in self._counts.items() if key[1] == day}
            used = self._counts.get((name, day), 0)
            if used >= limit:
                return False
            self._counts[(name, day)] = used + 1
            return True

    def days_remembered(self) -> int:
        with self._lock:
            return len({day for _, day in self._counts})


def client_ip(request: Request, trusted_hops: int = 1) -> str:
    """요청을 보낸 쪽의 IP.

    Cloud Run에서 앱이 보는 접속 상대는 Google의 프록시라서, 진짜 주소는 `X-Forwarded-For` 헤더로 온다.
    이 헤더의 앞부분은 보내는 사람이 마음대로 써넣을 수 있고, 프록시는 자기가 본 주소를 맨 뒤에 덧붙인다.
    그래서 맨 앞이 아니라 "뒤에서 trusted_hops번째"를 읽는다. 맨 앞을 읽으면 헤더를 바꿔 가며 제한을 피할 수 있다.
    (앞에 로드 밸런서를 하나 더 두면 2가 된다.)
    """
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    if len(forwarded) >= trusted_hops:
        return forwarded[-trusted_hops]
    return request.client.host if request.client else "unknown"
