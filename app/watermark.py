"""이미지 워터마크 삽입과 검출.

실제 삽입·추출은 공개 라이브러리 blind-watermark(DWT-DCT-SVD 방식)에 맡기고,
이 모듈은 그 위에 "검출 판정"을 얹는다.

라이브러리는 어떤 이미지를 넣어도 항상 비트열을 돌려준다. 워터마크가 없는 이미지에서는
무작위에 가까운 비트가 나올 뿐이다. 그래서 "워터마크가 있다/없다"는 우리가 정해야 한다.

    삽입하는 64비트 = 서명 48비트(비밀키에서 유도, 항상 같음) + 메시지 16비트(요청마다 지정)

검출할 때는 꺼낸 비트열의 앞 48비트가 서명과 몇 개 일치하는지 센다.
워터마크가 없다면 비트 하나가 우연히 맞을 확률은 1/2이므로, 48개 중 k개 이상 맞을 확률
(p-value)은 이항분포로 계산된다. 이 값이 허용 오탐률보다 작으면 "검출됨"으로 판정한다.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import warnings
from dataclasses import dataclass

import blind_watermark
import numpy as np
from blind_watermark import WaterMark

# 라이브러리가 처음 쓸 때 출력하는 안내문을 끈다(서버 로그가 지저분해지지 않게).
blind_watermark.bw_notes.close()

SIGNATURE_BITS = 48
MESSAGE_BITS = 16
PAYLOAD_BITS = SIGNATURE_BITS + MESSAGE_BITS
MAX_MESSAGE = 2**MESSAGE_BITS - 1

# 비트 하나가 이미지 안에 여러 번 반복해 들어가야 판정이 안정적이다.
# 한 변이 128px이면 비트당 4블록 x 3채널 = 12번 반복된다.
MIN_SIDE = 128

METHOD = f"blind-watermark {blind_watermark.__version__} (DWT-DCT-SVD)"


class ImageTooSmallError(ValueError):
    """이미지가 너무 작아 워터마크를 담을 수 없을 때."""


@dataclass(frozen=True)
class DetectionResult:
    detected: bool
    matched_bits: int
    total_bits: int
    bit_accuracy: float
    p_value: float
    threshold: float
    message: int | None


def binomial_tail(k: int, n: int) -> float:
    """공정한 동전을 n번 던져 앞면이 k번 이상 나올 확률."""
    return sum(math.comb(n, i) for i in range(k, n + 1)) / 2**n


class WatermarkEngine:
    def __init__(self, secret_key: str, false_positive_rate: float = 1e-6):
        if not secret_key:
            raise ValueError("secret_key가 비어 있습니다")
        if not 0 < false_positive_rate < 1:
            raise ValueError("false_positive_rate는 0과 1 사이여야 합니다")
        self.false_positive_rate = false_positive_rate

        # 비밀키 하나에서 세 가지 값을 뽑는다. 키가 다르면 셋 다 달라진다.
        digest = hmac.new(secret_key.encode(), b"watermark-practice/v1", hashlib.sha256).digest()
        self._password_img = int.from_bytes(digest[0:4], "big")  # 블록 안에서 계수를 섞는 순서
        self._password_wm = int.from_bytes(digest[4:8], "big")  # 비트열을 섞는 순서
        self._signature = np.unpackbits(np.frombuffer(digest[8:14], dtype=np.uint8)).astype(bool)

    def embed(self, image_bgr: np.ndarray, message: int = 0) -> np.ndarray:
        """워터마크를 넣은 이미지를 돌려준다. 입력과 같은 크기의 BGR uint8."""
        if not 0 <= message <= MAX_MESSAGE:
            raise ValueError(f"message는 0부터 {MAX_MESSAGE} 사이 정수여야 합니다")
        check_size(image_bgr)

        message_bits = np.array([(message >> i) & 1 for i in reversed(range(MESSAGE_BITS))], dtype=bool)
        payload = np.concatenate([self._signature, message_bits])

        marker = self._new_marker()
        marker.read_img(img=image_bgr)
        marker.read_wm(payload, mode="bit")  # payload는 방금 만든 배열이라 안에서 섞여도 괜찮다
        return np.clip(np.rint(marker.embed()), 0, 255).astype(np.uint8)

    def detect(self, image_bgr: np.ndarray) -> DetectionResult:
        check_size(image_bgr)

        with warnings.catch_warnings():
            # 단색 이미지에서는 라이브러리 내부의 평균 계산이 빈 배열을 만나 경고를 낸다.
            # 결과(검출 안 됨)는 맞으므로 로그에 남기지 않는다.
            warnings.simplefilter("ignore", RuntimeWarning)
            raw = self._new_marker().extract(embed_img=image_bgr, wm_shape=PAYLOAD_BITS, mode="bit")
        extracted = np.asarray(raw, dtype=bool)
        matched = int(np.count_nonzero(extracted[:SIGNATURE_BITS] == self._signature))
        p_value = binomial_tail(matched, SIGNATURE_BITS)
        detected = p_value <= self.false_positive_rate

        message = None
        if detected:
            message = int("".join("1" if bit else "0" for bit in extracted[SIGNATURE_BITS:]), 2)

        return DetectionResult(
            detected=detected,
            matched_bits=matched,
            total_bits=SIGNATURE_BITS,
            bit_accuracy=matched / SIGNATURE_BITS,
            p_value=p_value,
            threshold=self.false_positive_rate,
            message=message,
        )

    def _new_marker(self) -> WaterMark:
        # WaterMark 객체는 이미지 상태를 내부에 들고 있으므로 요청마다 새로 만든다.
        return WaterMark(password_img=self._password_img, password_wm=self._password_wm)


def check_size(image_bgr: np.ndarray) -> None:
    """워터마크를 담거나 읽기에 너무 작은 이미지면 ImageTooSmallError를 낸다."""
    height, width = image_bgr.shape[:2]
    if min(height, width) < MIN_SIDE:
        raise ImageTooSmallError(
            f"이미지가 너무 작습니다({width}x{height}). 가로와 세로 모두 {MIN_SIDE}px 이상이어야 합니다"
        )
