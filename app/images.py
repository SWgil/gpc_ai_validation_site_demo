"""올라온 파일을 검사해 이미지 배열로 바꾸고, 검출 결과를 응답 모양으로 만든다.

1단계의 `/v1/detect`(요청에 실려 온 파일)와 2단계의 워커(버킷에서 내려받은 파일)가
같은 검사와 같은 결과 형식을 쓰도록 한곳에 모아 둔다.
"""
from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from .config import Settings
from .watermark import METHOD, DetectionResult

ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP"}


class ImageRejected(ValueError):
    """받을 수 없는 파일. `status`는 HTTP로 답할 때 쓸 상태 코드다."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def too_large_error(settings: Settings) -> ImageRejected:
    return ImageRejected(413, f"파일이 너무 큽니다. 최대 {settings.max_upload_bytes}바이트까지 받습니다")


def decode_image(data: bytes, settings: Settings) -> np.ndarray:
    """파일 내용을 검사하고 BGR uint8 배열로 바꾼다."""
    if len(data) > settings.max_upload_bytes:
        raise too_large_error(settings)

    try:
        # open()은 헤더만 읽는다. 화소 수를 먼저 확인해, 압축을 풀면 거대해지는 파일을 걸러 낸다.
        picture = Image.open(io.BytesIO(data))
        if picture.format not in ALLOWED_FORMATS:
            raise ImageRejected(400, "지원하지 않는 이미지 형식입니다. PNG, JPEG, WebP만 받습니다")
        width, height = picture.size
        if width * height > settings.max_pixels:
            raise ImageRejected(
                413, f"이미지가 너무 큽니다({width}x{height}). 최대 {settings.max_pixels}화소까지 받습니다"
            )
        # 사진에 '회전' 정보(EXIF)가 있으면 실제로 돌려 놓고, 투명도·흑백은 RGB로 통일한다.
        rgb = np.asarray(ImageOps.exif_transpose(picture).convert("RGB"))
    except ImageRejected:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ImageRejected(400, "이미지 파일을 읽을 수 없습니다") from None

    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def detection_payload(result: DetectionResult, pixels: np.ndarray, c2pa: dict | None = None) -> dict:
    """검출 결과를 JSON으로 내보낼 dict로 만든다.

    `c2pa`는 5단계의 C2PA 검증 결과다(app/c2pa_check.py). 검증이 꺼져 있으면 None이고, 그때는 자리를 만들지 않는다.
    """
    height, width = pixels.shape[:2]
    payload = {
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
    if c2pa is not None:
        payload["c2pa"] = c2pa
    return payload
