"""Cloud Storage 구현(GcsUploadStorage) 테스트.

서명은 테스트 안에서 만든 임시 키로 실제 서명 코드를 돌려 주소의 모양을 확인한다.
내려받기와 PUT 업로드는 Cloud Storage 에뮬레이터가 떠 있을 때만 돈다.
"""
import os
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth import credentials as auth_credentials
from google.cloud import storage
from google.oauth2 import service_account

from app.gcp import GcsUploadStorage, SigningUnavailable, signing_arguments
from app.storage import ObjectMissing, ObjectTooLarge

SIGNER_EMAIL = "wm-api@test-project.iam.gserviceaccount.com"


@pytest.fixture(scope="module")
def key_credentials() -> service_account.Credentials:
    """키 파일로 만든 자격 증명. 키는 여기서 새로 만들어 쓰고 버린다."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    info = {"client_email": SIGNER_EMAIL, "private_key": pem, "token_uri": "https://oauth2.googleapis.com/token"}
    return service_account.Credentials.from_service_account_info(info)


class MetadataCredentials(auth_credentials.Credentials):
    """Cloud Run에서 받는 자격 증명 흉내: 개인 키가 없고, 갱신하면 토큰과 계정 이메일을 알게 된다."""

    def __init__(self):
        super().__init__()
        self.service_account_email = "default"
        self.refreshed = 0

    def refresh(self, request):
        self.refreshed += 1
        self.token = f"token-{self.refreshed}"
        self.service_account_email = SIGNER_EMAIL


class UserCredentials(auth_credentials.Credentials):
    """`gcloud auth application-default login`으로 받는 사람 계정 흉내: 서비스 계정이 아니다."""

    def refresh(self, request):
        self.token = "user-token"


# --- 서명 --------------------------------------------------------------------


def signed_upload(key_credentials, **overrides):
    # 에뮬레이터 환경 변수가 켜져 있어도 실제 Cloud Storage 주소로 서명하게 한다.
    client = storage.Client(
        project="test-project",
        credentials=key_credentials,
        client_options={"api_endpoint": "https://storage.googleapis.com"},
    )
    arguments = {
        "object_name": "uploads/abc",
        "content_type": "image/png",
        "max_bytes": 5000,
        "ttl": timedelta(seconds=120),
    } | overrides
    return GcsUploadStorage(client, "my-bucket", key_credentials).create_upload_url(**arguments)


def test_upload_url_points_at_exactly_one_object(key_credentials):
    upload = signed_upload(key_credentials)

    url = urlsplit(upload.url)
    assert (url.scheme, url.netloc, url.path) == ("https", "storage.googleapis.com", "/my-bucket/uploads/abc")
    assert upload.method == "PUT"


def test_upload_url_is_a_v4_signature_by_the_service_account_that_expires(key_credentials):
    upload = signed_upload(key_credentials, ttl=timedelta(seconds=120))

    query = parse_qs(urlsplit(upload.url).query)
    assert query["X-Goog-Algorithm"] == ["GOOG4-RSA-SHA256"]
    assert query["X-Goog-Credential"][0].startswith(SIGNER_EMAIL + "/")
    assert query["X-Goog-Expires"] == ["120"]
    assert len(query["X-Goog-Signature"][0]) == 512  # RSA 2048비트 서명을 16진수로 적은 길이


def test_content_type_and_size_limit_are_part_of_the_signature(key_credentials):
    upload = signed_upload(key_credentials, content_type="image/webp", max_bytes=5000)

    query = parse_qs(urlsplit(upload.url).query)
    # 서명에 들어간 헤더는 올릴 때 똑같이 보내야 한다. 다르게 보내면 Cloud Storage가 서명 불일치로 거절한다.
    assert query["X-Goog-SignedHeaders"] == ["content-type;host;x-goog-content-length-range"]
    assert upload.headers == {"Content-Type": "image/webp", "x-goog-content-length-range": "0,5000"}


def test_key_file_credentials_sign_locally(key_credentials):
    assert signing_arguments(key_credentials) == {"credentials": key_credentials}


def test_keyless_credentials_sign_through_iam_with_a_fresh_token():
    credentials = MetadataCredentials()

    arguments = signing_arguments(credentials)

    # 개인 키가 없으면 IAM의 signBlob API에 서명을 부탁한다. 누구 이름으로, 어떤 토큰으로 부를지 넘긴다.
    assert arguments == {"service_account_email": SIGNER_EMAIL, "access_token": "token-1"}


def test_credentials_that_are_not_a_service_account_cannot_sign():
    with pytest.raises(SigningUnavailable, match="서비스 계정"):
        signing_arguments(UserCredentials())


# --- 에뮬레이터 --------------------------------------------------------------


@pytest.fixture
def emulated() -> GcsUploadStorage:
    if not os.environ.get("STORAGE_EMULATOR_HOST"):
        pytest.skip("STORAGE_EMULATOR_HOST가 없어 Cloud Storage 테스트를 건너뜁니다")
    from app.gcp import EmulatorUploadStorage

    client = storage.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "wm-local"))
    bucket = client.create_bucket(f"test-{uuid.uuid4().hex}")
    return EmulatorUploadStorage(client, bucket.name)


def put(emulated: GcsUploadStorage, name: str, data: bytes) -> None:
    emulated._bucket.blob(name).upload_from_string(data, content_type="image/png")


def test_download_returns_the_uploaded_bytes(emulated):
    put(emulated, "uploads/a", b"image bytes")

    assert emulated.download("uploads/a", max_bytes=100) == b"image bytes"


def test_download_of_a_missing_object_is_reported(emulated):
    with pytest.raises(ObjectMissing):
        emulated.download("uploads/nothing-here", max_bytes=100)


def test_download_refuses_an_object_over_the_limit(emulated):
    put(emulated, "uploads/big", b"x" * 101)

    with pytest.raises(ObjectTooLarge):
        emulated.download("uploads/big", max_bytes=100)


def test_emulator_upload_url_accepts_a_put_with_the_returned_headers(emulated):
    import requests

    upload = emulated.create_upload_url("uploads/via-url", "image/png", 5000, timedelta(seconds=60))

    response = requests.request(upload.method, upload.url, data=b"put through the url", headers=upload.headers)

    assert response.status_code == 200
    assert emulated.download("uploads/via-url", max_bytes=5000) == b"put through the url"
