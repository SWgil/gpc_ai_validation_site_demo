"""워터마크 삽입·검출 HTTP API.

    GET  /           사용자 화면 (4단계, app/site.py)
    GET  /health     살아 있는지 확인 (Cloud Run은 z로 끝나는 경로 일부를 예약해 두어서 /healthz는 피한다)
    POST /v1/embed   이미지에 워터마크를 넣어 PNG로 돌려준다
    POST /v1/detect  이미지에 우리 워터마크가 있는지 판정한다
    GET  /docs       브라우저에서 눌러 볼 수 있는 API 문서(FastAPI가 자동 생성)

2단계의 업로드 흐름(/v1/uploads, /v1/jobs, /internal/pubsub/push)은 app/upload_flow.py에 있다.
3단계에서 붙은 것: 삽입에 API 키(app/security.py), 호출 제한(app/limits.py), 구조화 로그(app/logs.py).
4단계에서 붙은 것: 첫 화면과 그 파일, 화면용 설정(/v1/site-config). 모두 app/site.py에 있다.
5단계에서 붙은 것: 검출 결과 옆에 C2PA 검증 결과("c2pa"). app/provenance.py, app/c2pa_check.py.
6단계에서 바뀐 것: 넣기 화면(/embed)이 생겼고, 삽입용 키를 설정하지 않으면 누구나 넣을 수 있다. 대신 삽입에 하루 상한을 둔다.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated

import cv2
import numpy as np
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from fastapi.security import APIKeyHeader

from . import provenance
from .config import Settings
from .images import ImageRejected, decode_image, detection_payload
from .jobs import JobStore
from .limits import DailyQuota, MemoryDailyQuota, RateLimiter, client_ip
from .logs import TraceMiddleware, configure_logging, log_event
from .security import PushVerifier, api_key_matches
from .site import add_site
from .storage import UploadStorage
from .upload_flow import build_router
from .watermark import MAX_MESSAGE, ImageTooSmallError, WatermarkEngine, check_size

logger = logging.getLogger("watermark")


# /docs 화면에 "Authorize" 단추가 생겨 키를 넣고 눌러 볼 수 있다. 값 검사는 아래 require_embed_key가 한다.
_api_key_header = APIKeyHeader(
    name="X-API-Key", auto_error=False, description="워터마크 삽입용 API 키 (서버에 WM_EMBED_API_KEY를 설정했을 때만 필요)"
)


def create_app(
    settings: Settings,
    *,
    job_store: JobStore | None = None,
    upload_storage: UploadStorage | None = None,
    push_verifier: PushVerifier | None = None,
    daily_quota: DailyQuota | None = None,
    c2pa_checker: provenance.C2paChecker | None = None,
) -> FastAPI:
    """서버를 만든다.

    `job_store`와 `upload_storage`를 주지 않으면 업로드 흐름은 꺼진 채로 뜬다.
    `c2pa_checker`를 주지 않으면 C2PA 검증 없이 워터마크 결과만 돌려준다.
    `daily_quota`를 주지 않으면 삽입의 하루 상한은 이 프로세스의 메모리에 센다(업로드 주소의 상한은 세지 않는다).
    """
    settings.validate()
    engine = WatermarkEngine(settings.secret_key, settings.false_positive_rate)
    if settings.uses_dev_key:
        logger.warning("WM_SECRET_KEY가 설정되지 않아 개발용 기본 키를 씁니다. 배포할 때는 반드시 지정하세요.")
    if not settings.embed_api_key:
        logger.info(
            "WM_EMBED_API_KEY가 없어 /v1/embed를 누구나 부를 수 있습니다. 하루 상한(WM_DAILY_EMBED_LIMIT)은 %s입니다.",
            f"{settings.daily_embed_limit}건" if settings.daily_embed_limit > 0 else "없음",
        )
    embed_quota: DailyQuota = daily_quota if daily_quota is not None else MemoryDailyQuota()

    app = FastAPI(title="워터마크 검출 실습 API", version="0.5.0")
    app.add_middleware(TraceMiddleware, project_id=settings.project_id)

    limit_writes = _rate_limit(RateLimiter(settings.rate_limit_per_minute), settings, "write")
    limit_reads = _rate_limit(RateLimiter(settings.read_rate_limit_per_minute), settings, "read")

    def require_embed_key(request: Request, provided: Annotated[str | None, Depends(_api_key_header)]) -> None:
        """WM_EMBED_API_KEY를 설정했으면 그 키를 낸 요청만 통과시킨다.

        삽입은 "우리 워터마크를 찍어 주는" 기능이라, 아무나 쓸 수 있으면 "검출됨"은 "이 서비스로 넣었다"는 뜻일 뿐
        누가 넣었는지는 말해 주지 않는다. 6단계부터는 키를 설정하지 않으면(기본) 그렇게 열어 두고, 하루 상한으로 양만 막는다.
        5단계까지는 Cloud Run에서 키가 없으면 503으로 닫았다.
        """
        if not settings.embed_api_key:
            return  # 키 없이 열어 둔다
        if not api_key_matches(provided, settings.embed_api_key):
            log_event(
                logger, logging.WARNING, "embed_denied", "API 키가 없거나 틀린 삽입 요청을 거절했습니다",
                client_ip=client_ip(request, settings.trusted_proxy_hops),
            )
            raise HTTPException(401, "X-API-Key 헤더에 올바른 API 키가 필요합니다")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    # 아래 두 함수는 `async def`가 아니라 `def`다. 워터마크 계산은 CPU를 오래 쓰는 작업이라,
    # FastAPI가 별도 스레드에서 돌리도록 해야 그동안 다른 요청(/health 등)이 막히지 않는다.

    if settings.serves_api:

        # 의존성은 적힌 순서대로 돈다. 호출 제한이 먼저라, 키를 이것저것 넣어 보는 요청도 횟수에 걸린다.
        @app.post(
            "/v1/embed",
            response_class=Response,
            responses={200: {"content": {"image/png": {}}}},
            dependencies=[Depends(limit_writes), Depends(require_embed_key)],
        )
        def embed(
            image: Annotated[UploadFile, File(description="PNG, JPEG, WebP 이미지")],
            message: Annotated[int, Form(ge=0, le=MAX_MESSAGE, description="함께 넣을 16비트 숫자")] = 0,
        ) -> Response:
            pixels = _read_image(image, settings)
            _run(check_size, pixels)
            # 틀린 키, 읽을 수 없는 이미지, 너무 작은 이미지는 여기까지 오지 않는다. 실제로 넣어 주는 요청만 하루 상한에 센다.
            _count_embed(embed_quota, settings)
            marked = _run(engine.embed, pixels, message)
            ok, png = cv2.imencode(".png", marked)  # 무손실 PNG로 돌려준다
            if not ok:
                raise HTTPException(500, "결과 이미지를 만들지 못했습니다")
            return Response(png.tobytes(), media_type="image/png", headers={"X-Watermark-Message": str(message)})

        @app.post("/v1/detect", dependencies=[Depends(limit_writes)])
        def detect(image: Annotated[UploadFile, File(description="PNG, JPEG, WebP 이미지")]) -> dict:
            data = _read_upload(image, settings)
            pixels = _decode(data, settings)
            result = _run(engine.detect, pixels)
            # C2PA는 화소가 아니라 파일 자체에 붙어 있다. 그래서 풀어 낸 화소가 아니라 받은 바이트를 그대로 넘긴다.
            return detection_payload(result, pixels, provenance.checked(c2pa_checker, data))

    app.include_router(
        build_router(
            settings,
            engine,
            job_store,
            upload_storage,
            push_verifier=push_verifier,
            daily_quota=daily_quota,
            c2pa_checker=c2pa_checker,
            limit_writes=limit_writes,
            limit_reads=limit_reads,
        )
    )
    if settings.serves_api:
        # 화면은 마지막에 붙인다. "/static" 아래를 통째로 맡는 mount가 앞의 경로들을 가리지 않게 하기 위해서다.
        add_site(app, settings, limit_reads=limit_reads)
    return app


def _rate_limit(limiter: RateLimiter, settings: Settings, kind: str):
    """경로에 `dependencies=[Depends(...)]`로 붙이는 호출 제한. 넘으면 429와 Retry-After(초)를 돌려준다."""

    def dependency(request: Request) -> None:
        address = client_ip(request, settings.trusted_proxy_hops)
        wait = limiter.check(address)
        if wait:
            log_event(
                logger, logging.WARNING, "rate_limited", "호출 제한에 걸린 요청을 거절했습니다",
                client_ip=address, kind=kind, path=request.url.path,
            )
            raise HTTPException(
                429, f"요청이 너무 많습니다. {wait}초 뒤에 다시 시도해 주세요", headers={"Retry-After": str(wait)}
            )

    return dependency


def _count_embed(quota: DailyQuota, settings: Settings) -> None:
    """삽입 한 번을 하루 상한에 센다. 상한에 닿았으면 429. 모든 주소를 합쳐 세고, 날짜는 UTC로 바뀐다."""
    if settings.daily_embed_limit <= 0:
        return
    now = datetime.now(UTC)
    if quota.consume("embeds", now.date().isoformat(), settings.daily_embed_limit):
        return
    log_event(logger, logging.WARNING, "embed_quota_exhausted", "오늘 넣어 줄 수 있는 워터마크 수를 다 썼습니다")
    tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)
    raise HTTPException(
        429,
        f"오늘 워터마크를 넣을 수 있는 횟수(모두 합쳐 하루 {settings.daily_embed_limit}번)를 다 썼습니다. "
        "내일(UTC 기준) 다시 시도해 주세요",
        headers={"Retry-After": str(int((tomorrow - now).total_seconds()) + 1)},
    )


def _run(func, *args):
    try:
        return func(*args)
    except ImageTooSmallError as error:
        raise HTTPException(400, str(error)) from None


def _read_image(upload: UploadFile, settings: Settings) -> np.ndarray:
    """업로드된 파일을 검사하고 BGR uint8 배열로 바꾼다."""
    return _decode(_read_upload(upload, settings), settings)


def _read_upload(upload: UploadFile, settings: Settings) -> bytes:
    # 한도보다 1바이트 더 읽어 보면, 전체를 메모리에 올리지 않고도 초과 여부를 알 수 있다.
    return upload.file.read(settings.max_upload_bytes + 1)


def _decode(data: bytes, settings: Settings) -> np.ndarray:
    try:
        return decode_image(data, settings)
    except ImageRejected as error:
        raise HTTPException(error.status, error.message) from None


def _app_from_environment() -> FastAPI:
    settings = Settings.from_env()
    # 표준 출력으로 나간 로그는 Cloud Run이 Cloud Logging에 모아 준다. Cloud Run 위에서는 JSON으로 쓴다.
    configure_logging(settings.log_format)
    backends: dict = {}
    if settings.c2pa_enabled:
        # C2PA 라이브러리도 켰을 때만 불러온다. 신뢰 목록은 이미지에 함께 든 파일에서 읽는다(app/c2pa_trust/).
        from .c2pa_check import C2paVerifier, bundled_trust_lists

        backends["c2pa_checker"] = C2paVerifier(bundled_trust_lists())
    if settings.upload_flow_enabled:
        # Google Cloud 라이브러리는 업로드 흐름을 켰을 때만 불러온다. 1단계만 쓸 때는 필요 없고 시작도 빨라진다.
        from .gcp import build_backends

        backends.update(build_backends(settings))
    return create_app(settings, **backends)


# uvicorn이 `app.main:app`으로 불러 쓰는 실제 서버 객체
app = _app_from_environment()
