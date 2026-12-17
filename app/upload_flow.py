"""2단계: 업로드 흐름. (3단계에서 호출 제한과 push 요청 검증이 붙었다)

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
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Response
from pydantic import BaseModel

from . import provenance
from .config import Settings
from .images import ImageRejected, decode_image, detection_payload, too_large_error
from .jobs import DONE, FAILED, PENDING, Job, JobStore
from .limits import DailyQuota
from .logs import log_event
from .security import PushAuthError, PushVerifier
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
    *,
    push_verifier: PushVerifier | None = None,
    daily_quota: DailyQuota | None = None,
    c2pa_checker: provenance.C2paChecker | None = None,
    limit_writes: Callable[..., None],
    limit_reads: Callable[..., None],
) -> APIRouter:
    router = APIRouter()
    if settings.serves_api:
        _add_api_routes(router, settings, store, storage, daily_quota, limit_writes, limit_reads)
    if settings.serves_worker:
        _add_worker_routes(router, settings, engine, store, storage, push_verifier, c2pa_checker)
    return router


def _backends(store: JobStore | None, storage: UploadStorage | None) -> tuple[JobStore, UploadStorage]:
    if store is None or storage is None:
        raise HTTPException(
            503, "업로드 흐름이 꺼져 있습니다. WM_UPLOAD_BUCKET 환경 변수에 버킷 이름을 지정해야 합니다"
        )
    return store, storage


def _add_api_routes(
    router: APIRouter,
    settings: Settings,
    store: JobStore | None,
    storage: UploadStorage | None,
    daily_quota: DailyQuota | None,
    limit_writes: Callable[..., None],
    limit_reads: Callable[..., None],
) -> None:
    @router.post("/v1/uploads", status_code=201, dependencies=[Depends(limit_writes)])
    def start_upload(request: UploadRequest) -> dict:
        jobs, bucket = _backends(store, storage)
        if request.content_type not in CONTENT_TYPES:
            raise HTTPException(400, "지원하지 않는 이미지 형식입니다. PNG, JPEG, WebP만 받습니다")

        now = datetime.now(UTC)
        # 주소 하나는 버킷에 최대 10MB를 올릴 권한이다. 하루에 발급하는 수에 상한을 두어 저장 요금의 끝을 정한다.
        if daily_quota is not None and settings.daily_upload_limit > 0:
            if not daily_quota.consume("uploads", now.date().isoformat(), settings.daily_upload_limit):
                log_event(logger, logging.WARNING, "upload_quota_exhausted", "오늘 발급할 수 있는 업로드 주소를 다 썼습니다")
                tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)
                raise HTTPException(
                    429,
                    "오늘 받을 수 있는 업로드 수를 넘었습니다. 내일(UTC 기준) 다시 시도해 주세요",
                    headers={"Retry-After": str(int((tomorrow - now).total_seconds()) + 1)},
                )

        # 작업 ID가 곧 파일 이름이다. 무작위 128비트라 남의 작업 ID를 짐작해 결과를 볼 수 없다.
        job_id = uuid.uuid4().hex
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

    @router.get("/v1/jobs/{job_id}", dependencies=[Depends(limit_reads)])
    def get_job(job_id: str) -> dict:
        jobs, _ = _backends(store, storage)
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


def _add_worker_routes(
    router: APIRouter,
    settings: Settings,
    engine: WatermarkEngine,
    store: JobStore | None,
    storage: UploadStorage | None,
    push_verifier: PushVerifier | None,
    c2pa_checker: provenance.C2paChecker | None,
) -> None:
    def require_pubsub(authorization: Annotated[str | None, Header()] = None) -> None:
        """이 요청이 우리 push 구독에서 온 것인지 확인한다. 통과해야 아래 함수가 돈다."""
        if push_verifier is None:
            if settings.on_cloud_run:
                # 검증 설정 없이 Cloud Run에 올라간 경우. 아무나 부를 수 있는 채로 두지 않고 닫는다.
                log_event(
                    logger, logging.ERROR, "push_auth_not_configured",
                    "WM_PUSH_SERVICE_ACCOUNT와 WM_PUSH_AUDIENCE가 없어 push 요청을 받지 않습니다",
                )
                raise HTTPException(503, "push 요청 검증이 설정되지 않았습니다")
            return  # 로컬 에뮬레이터는 토큰을 붙이지 않는다
        try:
            push_verifier.verify(authorization)
        except PushAuthError as error:
            log_event(logger, logging.WARNING, "push_denied", "push 요청을 거절했습니다", reason=error.reason)
            # 왜 거절했는지는 로그에만 남긴다. 응답에 실으면 뚫으려는 쪽에 힌트가 된다.
            raise HTTPException(401, "인증에 실패했습니다") from None

    # Pub/Sub push 구독이 부르는 경로. 응답 코드가 곧 ack/nack이다.
    #   2xx  → "받았다". Pub/Sub은 이 메시지를 다시 보내지 않는다.
    #   그 외 → "못 받았다". Pub/Sub이 간격을 늘려 가며 다시 보낸다.
    # 그래서 다시 받아도 결과가 같을 일(이미지가 아님, 관계없는 알림)은 204로 끝내고,
    # 잠깐의 장애(저장소·DB 오류)는 예외를 그대로 내보내 500이 되게 한다.
    # `def`인 이유는 1단계와 같다: 검출이 CPU를 오래 쓰므로 별도 스레드에서 돌린다.
    @router.post(
        "/internal/pubsub/push", status_code=204, response_class=Response, dependencies=[Depends(require_pubsub)]
    )
    def pubsub_push(envelope: Any = Body()) -> Response:
        jobs, bucket = _backends(store, storage)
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

        result, error = _detect(bucket, job, settings, engine, c2pa_checker)
        status = DONE if error is None else FAILED
        if jobs.finish(job_id, status=status, result=result, error=error, now=datetime.now(UTC)):
            log_event(logger, logging.INFO, "job_finished", f"작업 {job_id}: {status}", job_id=job_id, status=status)
        return Response(status_code=204)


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
    bucket: UploadStorage,
    job: Job,
    settings: Settings,
    engine: WatermarkEngine,
    c2pa_checker: provenance.C2paChecker | None,
) -> tuple[dict | None, str | None]:
    """파일을 내려받아 검출한다. (결과, 오류 문구) 중 하나만 채워 돌려준다."""
    try:
        data = bucket.download(job.object_name, settings.max_upload_bytes)
        pixels = decode_image(data, settings)
        detection = engine.detect(pixels)
        # C2PA는 화소가 아니라 파일 자체에 붙어 있다. 그래서 풀어 낸 화소가 아니라 내려받은 바이트를 그대로 넘긴다.
        return detection_payload(detection, pixels, provenance.checked(c2pa_checker, data)), None
    except ObjectMissing:
        return None, "올라온 파일을 찾을 수 없습니다"
    except ObjectTooLarge:
        return None, too_large_error(settings).message
    except ImageRejected as error:
        return None, error.message
    except ImageTooSmallError as error:
        return None, str(error)
