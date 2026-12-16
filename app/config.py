"""환경 변수로 받는 설정.

Cloud Run은 설정을 환경 변수로 넘겨주는 것이 기본이다(`gcloud run deploy --set-env-vars`).
코드에 값을 박아 두지 않으면 같은 이미지를 개발·운영에서 그대로 쓸 수 있다.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

# 로컬에서 바로 돌려 볼 수 있게 하는 기본 키. 배포할 때는 반드시 WM_SECRET_KEY를 따로 준다.
DEV_SECRET_KEY = "dev-only-not-a-secret"


@dataclass(frozen=True)
class Settings:
    secret_key: str = DEV_SECRET_KEY
    false_positive_rate: float = 1e-6
    max_upload_bytes: int = 10 * 1024 * 1024  # 10MB
    max_pixels: int = 2048 * 2048  # 약 420만 화소. 이보다 크면 처리 시간과 메모리가 급격히 는다.

    @property
    def uses_dev_key(self) -> bool:
        return self.secret_key == DEV_SECRET_KEY

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        defaults = cls()
        return cls(
            secret_key=env.get("WM_SECRET_KEY") or defaults.secret_key,
            false_positive_rate=_number(env, "WM_FALSE_POSITIVE_RATE", float, defaults.false_positive_rate),
            max_upload_bytes=_number(env, "WM_MAX_UPLOAD_BYTES", int, defaults.max_upload_bytes),
            max_pixels=_number(env, "WM_MAX_PIXELS", int, defaults.max_pixels),
        )


def _number(env: Mapping[str, str], name: str, convert, default):
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        return convert(raw)
    except ValueError:
        raise ValueError(f"환경 변수 {name}의 값이 숫자가 아닙니다: {raw!r}") from None
