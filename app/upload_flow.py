"""2단계: 업로드 흐름.

    POST /v1/uploads           작업을 만들고, 파일을 Cloud Storage에 직접 올릴 주소(signed URL)를 준다
    (클라이언트가 그 주소로 PUT)
    POST /internal/pubsub/push 버킷의 "파일이 올라왔다" 알림을 Pub/Sub이 전달한다 → 검출 → 결과 저장
    GET  /v1/jobs/{job_id}     작업 상태와 검출 결과를 본다

파일이 API 서버를 거치지 않으므로 큰 파일도 서버의 요청 크기·시간 제한에 걸리지 않고,
검출은 요청과 따로 돌기 때문에 클라이언트가 연결을 붙잡고 기다릴 필요가 없다.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Response
from pydantic import BaseModel

from .config import Settings
from .images import ImageRejected, decode_image, detection_payload, too_large_error
from .jobs import DONE, FAILED, PENDING, Job, JobStore
from .storage import ObjectMissing, ObjectTooLarge, UploadStorage
from .watermark import ImageTooSmallError, WatermarkEngine

logger = logging.getLogger("watermark.upload")

OBJECT_PREFIX = "uploads/"
CONTENT_TYPES = ("image/png", "image/jpeg", "image/webp")
_JOB_ID = re.compile(r"[0-9a-f]{32}")
_FINALIZE = "OBJECT_FINALIZE"  # 파일 하나가 버킷에 온전히 올라왔을 때 Cloud Storage가 내는 이벤트


class UploadRequest(BaseModel):
    content_type: str = "image/png"


def build_router(
    settings: Settings,
    engine: WatermarkEngine,
    store: JobStore | None,
    storage: UploadStorage | None,
) -> APIRouter:
    router = APIRouter()

    def backends() -> tuple[JobStore, UploadStorage]:
        if store is None or storage is None:
            raise HTTPException(
                503, "업로드 흐름이 꺼져 있습니다. WM_UPLOAD_BUCKET 환경 변수에 버킷 이름을 지정해야 합니다"
            )
        return store, storage

    @router.post("/v1/uploads", status_code=201)
    def start_upload(request: UploadRequest) -> dict:
        jobs, bucket = backends()
        if request.content_type not in CONTENT_TYPES:
            raise HTTPException(400, "지원하지 않는 이미지 형식입니다. PNG, JPEG, WebP만 받습니다")

        # 작업 ID가 곧 파일 이름이다. 무작위 128비트라 남의 작업 ID를 짐작해 결과를 볼 수 없다.
        job_id = uuid.uuid4().hex
        now = datetime.now(UTC)
        ttl = timedelta(seconds=settings.signed_url_ttl_seconds)
        job = Job(
            id=job_id,
            status=PENDING,
            content_type=request.content_type,
            object_name=OBJECT_PREFIX + job_id,
            created_at=now,
            updated_at=now,
            expire_at=now + timedelta(days=settings.job_retention_days),
        )
        upload = bucket.create_upload_url(job.object_name, job.content_type, settings.max_upload_bytes, ttl)
        jobs.create(job)
        return {
            "job_id": job_id,
            "status": job.status,
            "upload": {
                "method": upload.method,
                "url": upload.url,
                "headers": upload.headers,
                "expires_at": (now + ttl).isoformat(),
            },
            "result_url": f"/v1/jobs/{job_id}",
        }

    @router.get("/v1/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        jobs, _ = backends()
        job = jobs.get(job_id) if _JOB_ID.fullmatch(job_id) else None
        if job is None:
            raise HTTPException(404, "그런 작업이 없습니다")
        return {
            "job_id": job.id,
            "status": job.status,
            "created_at": job.created_at.isoformat(),
            "updated_at": job.updated_at.isoformat(),
            "result": job.result,
            "error": job.error,
        }

    # Pub/Sub push 구독이 부르는 경로. 응답 코드가 곧 ack/nack이다.
    #   2xx  → "받았다". Pub/Sub은 이 메시지를 다시 보내지 않는다.
    #   그 외 → "못 받았다". Pub/Sub이 간격을 늘려 가며 다시 보낸다.
    # 그래서 다시 받아도 결과가 같을 일(이미지가 아님, 관계없는 알림)은 204로 끝내고,
    # 잠깐의 장애(저장소·DB 오류)는 예외를 그대로 내보내 500이 되게 한다.
    # `def`인 이유는 1단계와 같다: 검출이 CPU를 오래 쓰므로 별도 스레드에서 돌린다.
    @router.post("/internal/pubsub/push", status_code=204, response_class=Response)
    def pubsub_push(envelope: Any = Body()) -> Response:
        jobs, bucket = backends()
        attributes = _attributes(envelope)

        object_name = attributes.get("objectId")
        job_id = _job_id_of(object_name)
        if (
            attributes.get("eventType") != _FINALIZE
            or attributes.get("bucketId") != bucket.bucket_name
            or job_id is None
        ):
            logger.info("관계없는 알림을 건너뜁니다: %s %r", attributes.get("eventType"), object_name)
            return Response(status_code=204)

        job = jobs.get(job_id)
        if job is None or job.status != PENDING:
            # 발급한 적 없는 이름이거나, 같은 알림이 한 번 더 온 경우(Pub/Sub은 '적어도 한 번' 전달한다).
            logger.info("처리할 것이 없는 작업입니다: %s", job_id)
            return Response(status_code=204)

        result, error = _detect(bucket, job, settings, engine)
        status = DONE if error is None else FAILED
        if jobs.finish(job_id, status=status, result=result, error=error, now=datetime.now(UTC)):
            logger.info("작업 %s: %s", job_id, status)
        return Response(status_code=204)

    return router


def _job_id_of(object_name: Any) -> str | None:
    """`uploads/<작업 ID>` 꼴의 파일 이름에서 작업 ID를 꺼낸다. 그 꼴이 아니면 None."""
    if not isinstance(object_name, str) or not object_name.startswith(OBJECT_PREFIX):
        return None
    job_id = object_name.removeprefix(OBJECT_PREFIX)
    return job_id if _JOB_ID.fullmatch(job_id) else None


def _attributes(envelope: Any) -> dict:
    """Pub/Sub push 요청 본문에서 메시지 속성을 꺼낸다.

    Cloud Storage 알림은 어떤 버킷의 어떤 파일에 무슨 일이 있었는지를 속성에 담아 보낸다.
    """
    message = envelope.get("message") if isinstance(envelope, dict) else None
    attributes = message.get("attributes") if isinstance(message, dict) else None
    if not isinstance(attributes, dict):
        raise HTTPException(400, "Pub/Sub push 형식의 요청이 아닙니다")
    return attributes


def _detect(
    bucket: UploadStorage, job: Job, settings: Settings, engine: WatermarkEngine
) -> tuple[dict | None, str | None]:
    """파일을 내려받아 검출한다. (결과, 오류 문구) 중 하나만 채워 돌려준다."""
    try:
        data = bucket.download(job.object_name, settings.max_upload_bytes)
        pixels = decode_image(data, settings)
        return detection_payload(engine.detect(pixels), pixels), None
    except ObjectMissing:
        return None, "올라온 파일을 찾을 수 없습니다"
    except ObjectTooLarge:
        return None, too_large_error(settings).message
    except ImageRejected as error:
        return None, error.message
    except ImageTooSmallError as error:
        return None, str(error)
