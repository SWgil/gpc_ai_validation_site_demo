"""3단계 호출 제한: IP별 분당 제한과, 하루 전체 상한의 규칙."""
import os
import uuid

import pytest
from starlette.requests import Request

from app.limits import MemoryDailyQuota, RateLimiter, client_ip

from .fakes import InMemoryDailyQuota


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# --- IP별 분당 제한 ----------------------------------------------------------


def test_requests_within_the_limit_are_allowed():
    limiter = RateLimiter(3, clock=Clock())

    assert [limiter.check("1.2.3.4") for _ in range(3)] == [0, 0, 0]


def test_request_over_the_limit_is_told_how_long_to_wait():
    clock = Clock()
    limiter = RateLimiter(2, window_seconds=60, clock=clock)
    limiter.check("1.2.3.4")
    clock.now += 20
    limiter.check("1.2.3.4")

    assert limiter.check("1.2.3.4") == 40  # 창이 시작된 지 20초 지났으므로 40초 남았다


def test_limit_resets_when_the_window_passes():
    clock = Clock()
    limiter = RateLimiter(1, window_seconds=60, clock=clock)
    limiter.check("1.2.3.4")
    assert limiter.check("1.2.3.4") > 0

    clock.now += 60

    assert limiter.check("1.2.3.4") == 0


def test_each_address_is_counted_separately():
    limiter = RateLimiter(1, clock=Clock())
    limiter.check("1.2.3.4")

    assert limiter.check("5.6.7.8") == 0
    assert limiter.check("1.2.3.4") > 0


def test_zero_limit_means_no_limit():
    limiter = RateLimiter(0, clock=Clock())

    assert all(limiter.check("1.2.3.4") == 0 for _ in range(1000))


def test_memory_stays_bounded_when_addresses_keep_changing():
    clock = Clock()
    limiter = RateLimiter(5, window_seconds=60, clock=clock, max_keys=100)
    for n in range(100):
        limiter.check(f"10.0.0.{n}")
    clock.now += 61  # 앞의 100개는 모두 창이 지났다

    for n in range(50):
        limiter.check(f"10.0.1.{n}")

    assert len(limiter._windows) <= 100
    assert limiter.check("10.0.1.0") == 0  # 최근 기록은 남아 있다 (두 번째 요청으로 세어짐)
    assert limiter._windows["10.0.1.0"][1] == 2


# --- 클라이언트 IP -----------------------------------------------------------


def request_with(headers: dict[str, str], peer: str = "169.254.1.1") -> Request:
    raw = [(name.lower().encode(), value.encode()) for name, value in headers.items()]
    return Request({"type": "http", "headers": raw, "client": (peer, 12345)})


def test_client_ip_is_the_last_forwarded_address():
    # 앞의 두 값은 보내는 쪽이 써넣을 수 있다. 프록시가 덧붙인 맨 뒤 값만 믿는다.
    request = request_with({"X-Forwarded-For": "9.9.9.9, 8.8.8.8, 203.0.113.7"})

    assert client_ip(request) == "203.0.113.7"


def test_spoofed_first_address_does_not_change_the_client_ip():
    honest = request_with({"X-Forwarded-For": "203.0.113.7"})
    spoofed = request_with({"X-Forwarded-For": "1.1.1.1, 203.0.113.7"})

    assert client_ip(honest) == client_ip(spoofed) == "203.0.113.7"


def test_client_ip_behind_an_extra_proxy_counts_from_the_end():
    request = request_with({"X-Forwarded-For": "9.9.9.9, 203.0.113.7, 35.191.0.1"})

    assert client_ip(request, trusted_hops=2) == "203.0.113.7"


def test_client_ip_without_the_header_is_the_connected_peer():
    assert client_ip(request_with({}, peer="127.0.0.1")) == "127.0.0.1"


# --- 하루 전체 상한 ----------------------------------------------------------
# 같은 테스트를 테스트용 메모리 구현, 서버가 Firestore 없이 뜰 때 쓰는 메모리 구현(MemoryDailyQuota),
# Firestore 구현에 돌린다. Firestore 쪽은 에뮬레이터가 떠 있을 때만 돈다.


@pytest.fixture(params=["memory", "process", "firestore"])
def quota(request):
    if request.param == "memory":
        return InMemoryDailyQuota()
    if request.param == "process":
        return MemoryDailyQuota()
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST가 없어 Firestore 테스트를 건너뜁니다")
    from google.cloud import firestore

    from app.gcp import FirestoreDailyQuota

    client = firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "wm-local"))
    return FirestoreDailyQuota(client, collection=f"usage-test-{uuid.uuid4().hex}")


def test_quota_allows_up_to_the_limit_and_then_refuses(quota):
    results = [quota.consume("uploads", "2026-12-17", 3) for _ in range(5)]

    assert results == [True, True, True, False, False]


def test_quota_starts_over_on_a_new_day(quota):
    assert quota.consume("uploads", "2026-12-17", 1) is True
    assert quota.consume("uploads", "2026-12-17", 1) is False

    assert quota.consume("uploads", "2026-12-18", 1) is True


def test_quota_counts_each_name_separately(quota):
    assert quota.consume("uploads", "2026-12-17", 1) is True

    assert quota.consume("embeds", "2026-12-17", 1) is True


def test_process_quota_forgets_days_that_are_over():
    # 서버가 오래 떠 있어도 지난 날짜의 기록이 쌓이지 않는다.
    quota = MemoryDailyQuota()
    for day in ("2026-12-15", "2026-12-16", "2026-12-17"):
        assert quota.consume("embeds", day, 1) is True

    assert quota.days_remembered() == 1
