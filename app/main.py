"""워터마크 삽입·검출 HTTP API.

    GET  /health     살아 있는지 확인 (Cloud Run은 z로 끝나는 경로 일부를 예약해 두어서 /healthz는 피한다)
    POST /v1/embed   이미지에 워터마크를 넣어 PNG로 돌려준다
    POST /v1/detect  이미지에 우리 워터마크가 있는지 판정한다
    GET  /docs       브라우저에서 눌러 볼 수 있는 API 문서(FastAPI가 자동 생성)
"""
from __future__ import annotations

import io
import logging
from typing import Annotated

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from PIL import Image, ImageOps, UnidentifiedImageError

from .config import Settings
from .watermark import MAX_MESSAGE, METHOD, ImageTooSmallError, WatermarkEngine

logger = logging.getLogger("watermark")

ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP"}


def create_app(settings: Settings) -> FastAPI:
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
        height, width = pixels.shape[:2]
        return {
            "detected": result.detected,
            "message": result.message,
            "matched_bits": result.matched_bits,
            "total_bits": result.total_bits,
            "bit_accuracy": round(result.bit_accuracy, 4),
            "p_value": result.p_value,
            "threshold": result.threshold,
            "method": METHOD,
            "image": {"width": width, "height": height},
        }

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
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, f"파일이 너무 큽니다. 최대 {settings.max_upload_bytes}바이트까지 받습니다")

    try:
        # open()은 헤더만 읽는다. 화소 수를 먼저 확인해, 압축을 풀면 거대해지는 파일을 걸러 낸다.
        picture = Image.open(io.BytesIO(data))
        if picture.format not in ALLOWED_FORMATS:
            raise HTTPException(400, "지원하지 않는 이미지 형식입니다. PNG, JPEG, WebP만 받습니다")
        width, height = picture.size
        if width * height > settings.max_pixels:
            raise HTTPException(
                413, f"이미지가 너무 큽니다({width}x{height}). 최대 {settings.max_pixels}화소까지 받습니다"
            )
        # 사진에 '회전' 정보(EXIF)가 있으면 실제로 돌려 놓고, 투명도·흑백은 RGB로 통일한다.
        rgb = np.asarray(ImageOps.exif_transpose(picture).convert("RGB"))
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(400, "이미지 파일을 읽을 수 없습니다") from None

    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


# uvicorn이 `app.main:app`으로 불러 쓰는 실제 서버 객체
app = create_app(Settings.from_env())
