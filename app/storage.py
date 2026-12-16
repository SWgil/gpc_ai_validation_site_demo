"""업로드된 파일을 두는 곳(Cloud Storage 버킷)의 규칙.

실제 구현은 app/gcp.py의 GcsUploadStorage다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol


@dataclass(frozen=True)
class SignedUpload:
    """클라이언트가 파일을 직접 올릴 때 쓰는 주소와, 그때 반드시 함께 보내야 하는 헤더."""

    url: str
    method: str
    headers: dict[str, str]


class ObjectMissing(Exception):
    """버킷에 그 파일이 없다."""


class ObjectTooLarge(Exception):
    """파일이 허용 크기를 넘는다."""


class UploadStorage(Protocol):
    bucket_name: str

    def create_upload_url(self, object_name: str, content_type: str, max_bytes: int, ttl: timedelta) -> SignedUpload:
        """`object_name` 한 곳에, 정해진 형식과 크기로, `ttl` 동안만 올릴 수 있는 주소를 만든다."""

    def download(self, object_name: str, max_bytes: int) -> bytes:
        """파일 내용을 읽는다. 없으면 ObjectMissing, `max_bytes`를 넘으면 ObjectTooLarge."""
