"""작업 저장소가 지켜야 하는 규칙.

같은 테스트를 메모리 구현(테스트 대역)과 Firestore 구현 양쪽에 돌려, 둘이 똑같이 동작하는지 본다.
Firestore 쪽은 에뮬레이터가 떠 있을 때만 돈다(README의 "로컬에서 에뮬레이터로 돌려 보기" 참고).
"""
import os
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.jobs import DONE, FAILED, PENDING, Job

from .fakes import InMemoryJobStore

NOW = datetime(2026, 12, 16, 9, 0, 0, 123456, tzinfo=UTC)


@pytest.fixture(params=["memory", "firestore"])
def store(request):
    if request.param == "memory":
        return InMemoryJobStore()
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST가 없어 Firestore 테스트를 건너뜁니다")
    from google.cloud import firestore

    from app.gcp import FirestoreJobStore

    client = firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "wm-local"))
    return FirestoreJobStore(client, collection=f"jobs-test-{uuid.uuid4().hex}")  # 테스트마다 빈 컬렉션


def new_job() -> Job:
    job_id = uuid.uuid4().hex
    return Job(
        id=job_id,
        status=PENDING,
        content_type="image/png",
        object_name=f"uploads/{job_id}",
        created_at=NOW,
        updated_at=NOW,
        expire_at=NOW + timedelta(days=7),
    )


def test_created_job_reads_back_unchanged(store):
    job = new_job()

    store.create(job)

    assert store.get(job.id) == job


def test_missing_job_reads_as_none(store):
    assert store.get(uuid.uuid4().hex) is None


def test_finishing_a_pending_job_stores_its_result(store):
    job = new_job()
    store.create(job)
    later = NOW + timedelta(seconds=5)
    result = {"detected": True, "message": 7, "p_value": 3.5e-15, "image": {"width": 512, "height": 384}}

    changed = store.finish(job.id, status=DONE, result=result, error=None, now=later)

    assert changed is True
    assert store.get(job.id) == replace(job, status=DONE, result=result, updated_at=later)


def test_finishing_with_an_error_stores_the_error(store):
    job = new_job()
    store.create(job)

    store.finish(job.id, status=FAILED, result=None, error="이미지 파일을 읽을 수 없습니다", now=NOW)

    stored = store.get(job.id)
    assert (stored.status, stored.error, stored.result) == (FAILED, "이미지 파일을 읽을 수 없습니다", None)


def test_finished_job_is_not_overwritten_by_a_second_finish(store):
    job = new_job()
    store.create(job)
    store.finish(job.id, status=DONE, result={"detected": True}, error=None, now=NOW)

    changed = store.finish(job.id, status=FAILED, result=None, error="늦게 온 중복", now=NOW + timedelta(seconds=9))

    assert changed is False
    stored = store.get(job.id)
    assert (stored.status, stored.result, stored.error, stored.updated_at) == (DONE, {"detected": True}, None, NOW)


def test_finishing_a_missing_job_changes_nothing(store):
    job_id = uuid.uuid4().hex

    assert store.finish(job_id, status=DONE, result={}, error=None, now=NOW) is False
    assert store.get(job_id) is None
