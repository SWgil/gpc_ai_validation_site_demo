"""워터마크 삽입·검출 HTTP API.

    GET  /health     살아 있는지 확인 (Cloud Run은 z로 끝나는 경로 일부를 예약해 두어서 /healthz는 피한다)
    POST /v1/embed   이미지에 워터마크를 넣어 PNG로 돌려준다
    POST /v1/detect  이미지에 우리 워터마크가 있는지 판정한다
    GET  /docs       브라우저에서 눌러 볼 수 있는 API 문서(FastAPI가 자동 생성)

2단계의 업로드 흐름(/v1/uploads, /v1/jobs, /internal/pubsub/push)은 app/upload_flow.py에 있다.
"""
from __future__ import annotations

import logging
from typing import Annotated

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response

from .config import Settings
from .images import ImageRejected, decode_image, detection_payload
from .jobs import JobStore
from .storage import UploadStorage
from .upload_flow import build_router
from .watermark import MAX_MESSAGE, ImageTooSmallError, WatermarkEngine

logger = logging.getLogger("watermark")


def create_app(
    settings: Settings,
    *,
    job_store: JobStore | None = None,
    upload_storage: UploadStorage | None = None,
) -> FastAPI:
    """서버를 만든다. `job_store`와 `upload_storage`를 주지 않으면 업로드 흐름은 꺼진 채로 뜬다."""
    engine = WatermarkEngine(settings.secret_key, settings.false_positive_rate)
    if settings.uses_dev_key:
        logger.warning("WM_SECRET_KEY가 설정되지 않아 개발용 기본 키를 씁니다. 배포할 때는 반드시 지정하세요.")

    app = FastAPI(title="워터마크 검출 실습 API", version="0.1.0")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    # 아래 두 함수는 `async def`가 아니라 `def`다. 워터마크 계산은 CPU를 오래 쓰는 작업이라,
    # FastAPI가 별도 스레드에서 돌리도록 해야 그동안 다른 요청(/health 등)이 막히지 않는다.

    @app.post("/v1/embed", response_class=Response, responses={200: {"content": {"image/png": {}}}})
    def embed(
        image: Annotated[UploadFile, File(description="PNG, JPEG, WebP 이미지")],
        message: Annotated[int, Form(ge=0, le=MAX_MESSAGE, description="함께 넣을 16비트 숫자")] = 0,
    ) -> Response:
        pixels = _read_image(image, settings)
        marked = _run(engine.embed, pixels, message)
        ok, png = cv2.imencode(".png", marked)  # 무손실 PNG로 돌려준다
        if not ok:
            raise HTTPException(500, "결과 이미지를 만들지 못했습니다")
        return Response(png.tobytes(), media_type="image/png", headers={"X-Watermark-Message": str(message)})

    @app.post("/v1/detect")
    def detect(image: Annotated[UploadFile, File(description="PNG, JPEG, WebP 이미지")]) -> dict:
        pixels = _read_image(image, settings)
        result = _run(engine.detect, pixels)
        return detection_payload(result, pixels)

    app.include_router(build_router(settings, engine, job_store, upload_storage))
    return app


def _run(func, *args):
    try:
        return func(*args)
    except ImageTooSmallError as error:
        raise HTTPException(400, str(error)) from None


def _read_image(upload: UploadFile, settings: Settings) -> np.ndarray:
    """업로드된 파일을 검사하고 BGR uint8 배열로 바꾼다."""
    # 한도보다 1바이트 더 읽어 보면, 전체를 메모리에 올리지 않고도 초과 여부를 알 수 있다.
    data = upload.file.read(settings.max_upload_bytes + 1)
    try:
        return decode_image(data, settings)
    except ImageRejected as error:
        raise HTTPException(error.status, error.message) from None


def _app_from_environment() -> FastAPI:
    # 표준 출력으로 나간 로그는 Cloud Run이 Cloud Logging에 모아 준다.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    if not settings.upload_flow_enabled:
        return create_app(settings)
    # Google Cloud 라이브러리는 업로드 흐름을 켰을 때만 불러온다. 1단계만 쓸 때는 필요 없고 시작도 빨라진다.
    from .gcp import build_backends

    return create_app(settings, **build_backends(settings))


# uvicorn이 `app.main:app`으로 불러 쓰는 실제 서버 객체
app = _app_from_environment()
