"""검출 작업 한 건의 기록과, 그것을 보관하는 저장소의 규칙.

실제 저장소는 Firestore다(app/gcp.py의 FirestoreJobStore). 여기에는 Google Cloud에 기대지 않는
정의만 두어, 테스트에서는 메모리 구현을 끼워 쓸 수 있게 한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

PENDING = "pending"  # 업로드 주소를 발급했고, 아직 검출 결과가 없다
DONE = "done"  # 검출을 마쳤다 (워터마크가 있든 없든)
FAILED = "failed"  # 올라온 파일을 처리할 수 없었다 (이미지가 아님, 너무 큼 등)


@dataclass(frozen=True)
class Job:
    id: str
    status: str
    content_type: str
    object_name: str  # 버킷 안에서의 파일 이름 (uploads/<작업 ID>)
    created_at: datetime
    updated_at: datetime
    expire_at: datetime  # Firestore TTL 정책이 이 시각이 지난 문서를 지운다
    result: dict | None = None
    error: str | None = None


class JobStore(Protocol):
    def create(self, job: Job) -> None:
        """새 작업을 기록한다."""

    def get(self, job_id: str) -> Job | None:
        """작업을 읽는다. 없으면 None."""

    def finish(self, job_id: str, *, status: str, result: dict | None, error: str | None, now: datetime) -> bool:
        """pending인 작업에 결과를 적는다.

        이미 끝난 작업이거나 없는 작업이면 아무것도 바꾸지 않고 False를 돌려준다.
        Pub/Sub은 같은 알림을 두 번 보낼 수 있으므로, 먼저 적힌 결과가 덮이지 않아야 한다.
        """
