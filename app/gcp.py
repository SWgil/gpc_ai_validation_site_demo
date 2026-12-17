"""Google Cloud에 실제로 붙는 구현: Firestore 작업 저장소와 Cloud Storage 업로드 저장소.

업로드 흐름이 켜져 있을 때(WM_UPLOAD_BUCKET 지정)만 불러온다.
인증은 "애플리케이션 기본 자격 증명(ADC)"을 쓴다. Cloud Run에서는 서비스에 붙인 서비스 계정이
자동으로 잡히므로 코드나 이미지에 키 파일을 넣지 않는다.
"""
from __future__ import annotations

import os
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import google.auth
from google.api_core.exceptions import NotFound
from google.auth import credentials as auth_credentials
from google.auth.transport.requests import Request
from google.cloud import firestore, storage

from .config import Settings
from .jobs import PENDING, Job
from .security import GooglePushVerifier
from .storage import ObjectMissing, ObjectTooLarge, SignedUpload

_CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"


# --- Firestore ---------------------------------------------------------------


class FirestoreJobStore:
    """작업 한 건을 `<컬렉션>/<작업 ID>` 문서 하나로 둔다."""

    def __init__(self, client: firestore.Client, collection: str = "jobs"):
        self._client = client
        self._collection = client.collection(collection)

    def create(self, job: Job) -> None:
        document = asdict(job)
        del document["id"]  # 문서 이름이 곧 ID다
        self._collection.document(job.id).create(document)  # 같은 ID가 이미 있으면 실패한다

    def get(self, job_id: str) -> Job | None:
        snapshot = self._collection.document(job_id).get()
        if not snapshot.exists:
            return None
        return Job(id=snapshot.id, **snapshot.to_dict())

    def finish(self, job_id: str, *, status: str, result: dict | None, error: str | None, now: datetime) -> bool:
        changes = {"status": status, "result": result, "error": error, "updated_at": now}
        return _finish_if_pending(self._client.transaction(), self._collection.document(job_id), changes)


@firestore.transactional
def _finish_if_pending(transaction, reference, changes: dict) -> bool:
    # "읽고 → 확인하고 → 쓰기"를 트랜잭션으로 묶는다. 같은 알림이 두 인스턴스에 동시에 와도
    # 한쪽만 쓰고, 다른 쪽은 Firestore가 이 함수를 다시 돌려 "이미 끝남"을 보게 된다.
    snapshot = reference.get(transaction=transaction)
    if not snapshot.exists or snapshot.get("status") != PENDING:
        return False
    transaction.update(reference, changes)
    return True


class FirestoreDailyQuota:
    """하루 사용량을 `<컬렉션>/<이름>-<날짜>` 문서 하나에 센다.

    인스턴스가 여러 개여도 같은 문서를 보므로 전체 상한이 지켜진다.
    요청 하나에 읽기 1번과 쓰기 1번이 더 든다(한도에 닿은 뒤로는 읽기만).
    """

    def __init__(self, client: firestore.Client, collection: str = "usage", retention_days: int = 7):
        self._client = client
        self._collection = client.collection(collection)
        self._retention = timedelta(days=retention_days)

    def consume(self, name: str, day: str, limit: int) -> bool:
        reference = self._collection.document(f"{name}-{day}")
        # 지난 날짜의 문서는 필요 없다. 작업 문서처럼 expire_at을 적어 두면 TTL 정책이 지운다(README 9-4).
        expire_at = datetime.now(UTC) + self._retention
        return _count_up_to(self._client.transaction(), reference, limit, expire_at)


@firestore.transactional
def _count_up_to(transaction, reference, limit: int, expire_at: datetime) -> bool:
    # "읽고 → 비교하고 → 쓰기"를 트랜잭션으로 묶어야 두 인스턴스가 동시에 마지막 한 자리를 가져가지 못한다.
    snapshot = reference.get(transaction=transaction)
    count = snapshot.get("count") if snapshot.exists else 0
    if count >= limit:
        return False
    transaction.set(reference, {"count": count + 1, "expire_at": expire_at})
    return True


# --- Cloud Storage -----------------------------------------------------------


class SigningUnavailable(RuntimeError):
    """지금 자격 증명으로는 signed URL을 만들 수 없다."""


def signing_arguments(credentials: auth_credentials.Credentials) -> dict:
    """`generate_signed_url`에 넘길 서명 수단을 고른다.

    signed URL은 서비스 계정의 개인 키로 만든 서명이다.
    - 키 파일로 만든 자격 증명은 개인 키를 들고 있으니 그 자리에서 서명한다.
    - Cloud Run의 자격 증명에는 개인 키가 없다(메타데이터 서버가 토큰만 내준다). 이때는 IAM의
      signBlob API에 "이 서비스 계정 이름으로 서명해 달라"고 부탁한다. 그래서 서비스 계정에
      자기 자신에 대한 `roles/iam.serviceAccountTokenCreator` 역할이 필요하다.
    """
    if isinstance(credentials, auth_credentials.Signing):
        return {"credentials": credentials}

    if not credentials.valid:
        credentials.refresh(Request())  # 토큰을 새로 받는다. Cloud Run에서는 이때 계정 이메일도 채워진다.
    email = getattr(credentials, "service_account_email", None)
    if not email or email == "default":
        raise SigningUnavailable(
            "서비스 계정이 아닌 자격 증명으로는 signed URL을 만들 수 없습니다. "
            "로컬에서는 `gcloud auth application-default login --impersonate-service-account=<서비스 계정>`으로 "
            "서비스 계정을 빌려 쓰세요"
        )
    return {"service_account_email": email, "access_token": credentials.token}


class GcsUploadStorage:
    def __init__(self, client: storage.Client, bucket_name: str, credentials: auth_credentials.Credentials | None):
        self.bucket_name = bucket_name
        self._bucket = client.bucket(bucket_name)
        self._credentials = credentials

    def create_upload_url(self, object_name: str, content_type: str, max_bytes: int, ttl: timedelta) -> SignedUpload:
        # 이 헤더를 서명에 넣으면 Cloud Storage가 범위를 벗어난 크기의 업로드를 받지 않는다.
        # signed URL만으로는 "얼마나 큰 파일을" 올릴지 막을 수 없기 때문에 필요하다.
        extra_headers = {"x-goog-content-length-range": f"0,{max_bytes}"}
        url = self._bucket.blob(object_name).generate_signed_url(
            version="v4",
            method="PUT",
            expiration=ttl,
            content_type=content_type,
            headers=dict(extra_headers),  # 라이브러리가 넘겨받은 dict에 Host를 써넣으므로 사본을 준다
            **signing_arguments(self._credentials),
        )
        return SignedUpload(url=url, method="PUT", headers={"Content-Type": content_type, **extra_headers})

    def download(self, object_name: str, max_bytes: int) -> bytes:
        blob = self._bucket.get_blob(object_name)  # 내용은 받지 않고 크기 등 정보만 먼저 읽는다
        if blob is None:
            raise ObjectMissing(object_name)
        if blob.size > max_bytes:
            raise ObjectTooLarge(object_name)
        try:
            return blob.download_as_bytes()
        except NotFound:
            raise ObjectMissing(object_name) from None


class EmulatorUploadStorage(GcsUploadStorage):
    """로컬 에뮬레이터(fake-gcs-server)용. 서명할 키가 없으므로 서명 없는 주소를 돌려준다.

    에뮬레이터는 서명을 검사하지 않고, 주소에 `X-Goog-Algorithm`이 있으면 signed URL 업로드로 받아 준다.
    실제 Cloud Storage에서는 쓸 수 없는 주소다.
    """

    def __init__(self, client: storage.Client, bucket_name: str):
        super().__init__(client, bucket_name, credentials=None)
        self._endpoint = client.api_endpoint.rstrip("/")

    def create_upload_url(self, object_name: str, content_type: str, max_bytes: int, ttl: timedelta) -> SignedUpload:
        url = f"{self._endpoint}/{self.bucket_name}/{object_name}?X-Goog-Algorithm=GOOG4-RSA-SHA256"
        headers = {"Content-Type": content_type, "x-goog-content-length-range": f"0,{max_bytes}"}
        return SignedUpload(url=url, method="PUT", headers=headers)


# --- 조립 --------------------------------------------------------------------


def build_backends(settings: Settings) -> dict:
    """`create_app`에 넘길 실제 저장소들을 만든다."""
    if os.environ.get("STORAGE_EMULATOR_HOST"):
        upload_storage: GcsUploadStorage = EmulatorUploadStorage(storage.Client(), settings.upload_bucket)
    else:
        credentials, project = google.auth.default(scopes=[_CLOUD_PLATFORM])
        client = storage.Client(project=project, credentials=credentials)
        upload_storage = GcsUploadStorage(client, settings.upload_bucket, credentials)
    database = firestore.Client()
    backends = {
        "job_store": FirestoreJobStore(database, settings.jobs_collection),
        "upload_storage": upload_storage,
        "daily_quota": FirestoreDailyQuota(database, settings.usage_collection, settings.job_retention_days),
    }
    if settings.push_auth_configured:
        backends["push_verifier"] = GooglePushVerifier(
            settings.push_audience, settings.push_service_account, signature_mode=settings.push_signature
        )
    return backends
