"""테스트용 이미지 생성기.

실제 사진 파일을 저장소에 넣지 않으려고, 사진과 비슷한 성질(부드러운 명암 + 질감)을
가진 이미지를 난수 시드로 만들어 쓴다. 시드가 같으면 항상 같은 이미지가 나온다.
"""
import cv2
import numpy as np
import pytest


def make_photo_like(seed: int = 0, height: int = 384, width: int = 512) -> np.ndarray:
    rng = np.random.default_rng(seed)
    # 작은 난수 격자를 크게 늘려 부드러운 명암을 만든다.
    coarse = rng.uniform(40, 215, size=(6, 8, 3)).astype(np.float32)
    image = cv2.resize(coarse, (width, height), interpolation=cv2.INTER_CUBIC)
    # 중간 크기 무늬와 고운 질감을 더한다.
    mid = rng.normal(0, 18, size=(height // 8, width // 8, 3)).astype(np.float32)
    image += cv2.resize(mid, (width, height), interpolation=cv2.INTER_LINEAR)
    image += rng.normal(0, 4, size=(height, width, 3)).astype(np.float32)
    return np.clip(image, 0, 255).astype(np.uint8)


@pytest.fixture
def photo() -> np.ndarray:
    return make_photo_like(seed=1)
