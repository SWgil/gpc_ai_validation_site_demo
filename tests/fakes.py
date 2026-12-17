"""테스트 대역: Firestore와 Cloud Storage, 토큰 검증 자리에 끼우는 메모리 구현.

실제 구현(app/jobs.py의 FirestoreJobStore, app/storage.py의 GcsUploadStorage)과 같은 규칙을
지키는지는 tests/test_job_store.py와 tests/test_storage.py가 따로 확인한다.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from app.jobs import PENDING, Job
from app.security import PushAuthError
from app.storage import ObjectMissing, ObjectTooLarge, SignedUpload


class InMemoryJobStore:
    def __init__(self):
        self.jobs: dict[str, Job] = {}

    def create(self, job: Job) -> None:
        self.jobs[job.id] = job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def finish(self, job_id: str, *, status: str, result: dict | None, error: str | None, now: datetime) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.status != PENDING:
            return False
        self.jobs[job_id] = replace(job, status=status, result=result, error=error, updated_at=now)
        return True


class FakeStorage:
    def __init__(self, bucket_name: str = "test-bucket"):
        self.bucket_name = bucket_name
        self.objects: dict[str, bytes] = {}
        self.issued: list[dict] = []
        self.downloads: list[str] = []
        self.download_error: Exception | None = None

    def create_upload_url(self, object_name: str, content_type: str, max_bytes: int, ttl: timedelta) -> SignedUpload:
        self.issued.append(
            {"object_name": object_name, "content_type": content_type, "max_bytes": max_bytes, "ttl": ttl}
        )
        return SignedUpload(
            url=f"https://storage.test/{self.bucket_name}/{object_name}?signature=fake",
            method="PUT",
            headers={"Content-Type": content_type, "x-goog-content-length-range": f"0,{max_bytes}"},
        )

    def download(self, object_name: str, max_bytes: int) -> bytes:
        self.downloads.append(object_name)
        if self.download_error is not None:
            raise self.download_error
        if object_name not in self.objects:
            raise ObjectMissing(object_name)
        data = self.objects[object_name]
        if len(data) > max_bytes:
            raise ObjectTooLarge(object_name)
        return data


class InMemoryDailyQuota:
    def __init__(self):
        self.counts: dict[tuple[str, str], int] = {}

    def consume(self, name: str, day: str, limit: int) -> bool:
        used = self.counts.get((name, day), 0)
        if used >= limit:
            return False
        self.counts[(name, day)] = used + 1
        return True


class FakePushVerifier:
    """정해 둔 헤더 값 하나만 통과시킨다. 실제 토큰 검증은 tests/test_security.py가 따로 확인한다."""

    def __init__(self, accepted: str = "Bearer pubsub-token"):
        self.accepted = accepted
        self.seen: list[str | None] = []

    def verify(self, authorization: str | None) -> None:
        self.seen.append(authorization)
        if authorization != self.accepted:
            raise PushAuthError("테스트: 받아들이지 않는 토큰")
