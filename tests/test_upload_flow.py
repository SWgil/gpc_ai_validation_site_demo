"""2단계 업로드 흐름: 업로드 주소 발급 → (버킷 알림) → 검출 → 결과 조회."""
import base64
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

from .conftest import make_photo_like
from .fakes import FakeStorage, InMemoryJobStore
from .test_api import encode

BUCKET = "test-bucket"


class Flow:
    """테스트 하나가 쓰는 서버와 대역 묶음."""

    def __init__(self, **overrides):
        self.settings = Settings(secret_key="flow-test-key", upload_bucket=BUCKET, **overrides)
        self.store = InMemoryJobStore()
        self.storage = FakeStorage(BUCKET)
        app = create_app(self.settings, job_store=self.store, upload_storage=self.storage)
        self.client = TestClient(app, raise_server_exceptions=False)

    def start(self, content_type: str = "image/png") -> dict:
        response = self.client.post("/v1/uploads", json={"content_type": content_type})
        assert response.status_code == 201, response.text
        return response.json()

    def upload(self, job: dict, data: bytes) -> str:
        """클라이언트가 signed URL로 올린 것처럼 버킷에 파일을 둔다."""
        object_name = f"uploads/{job['job_id']}"
        self.storage.objects[object_name] = data
        return object_name

    def notify(self, object_name: str, *, bucket: str = BUCKET, event: str = "OBJECT_FINALIZE"):
        """Cloud Storage 알림을 Pub/Sub이 push로 전달하는 요청을 흉내 낸다."""
        return self.client.post("/internal/pubsub/push", json=gcs_notification(object_name, bucket, event))

    def job(self, job_id: str) -> dict:
        response = self.client.get(f"/v1/jobs/{job_id}")
        assert response.status_code == 200, response.text
        return response.json()

    def marked_png(self, message: int) -> bytes:
        photo = encode(make_photo_like(seed=3))
        response = self.client.post(
            "/v1/embed", files={"image": ("in.png", photo, "image/png")}, data={"message": str(message)}
        )
        assert response.status_code == 200
        return response.content


def gcs_notification(object_name: str, bucket: str = BUCKET, event: str = "OBJECT_FINALIZE") -> dict:
    return {
        "message": {
            "attributes": {
                "eventType": event,
                "bucketId": bucket,
                "objectId": object_name,
                "objectGeneration": "1700000000000000",
                "payloadFormat": "JSON_API_V1",
            },
            "data": base64.b64encode(b'{"kind": "storage#object"}').decode(),
            "messageId": "1",
            "publishTime": "2026-12-16T09:00:00Z",
        },
        "subscription": "projects/p/subscriptions/detect-jobs-push",
    }


@pytest.fixture
def flow() -> Flow:
    return Flow()


# --- 업로드 주소 발급 -------------------------------------------------------


def test_starting_an_upload_returns_where_and_how_to_put_the_file(flow):
    body = flow.start("image/jpeg")

    assert body["status"] == "pending"
    assert body["result_url"] == f"/v1/jobs/{body['job_id']}"
    upload = body["upload"]
    assert upload["method"] == "PUT"
    assert upload["url"].startswith(f"https://storage.test/{BUCKET}/uploads/{body['job_id']}")
    assert upload["headers"]["Content-Type"] == "image/jpeg"


def test_upload_url_is_limited_to_the_configured_size_and_lifetime():
    flow = Flow(max_upload_bytes=5000, signed_url_ttl_seconds=120)

    body = flow.start()

    issued = flow.storage.issued[0]
    assert issued["max_bytes"] == 5000
    assert issued["ttl"] == timedelta(seconds=120)
    expires_at = datetime.fromisoformat(body["upload"]["expires_at"])
    assert timedelta(seconds=110) < expires_at - datetime.now(UTC) <= timedelta(seconds=120)


def test_each_upload_gets_its_own_unguessable_job_id(flow):
    first, second = flow.start(), flow.start()

    assert first["job_id"] != second["job_id"]
    assert len(first["job_id"]) == 32  # 무작위 128비트를 16진수로 적은 것


def test_started_job_is_pending_until_the_file_is_processed(flow):
    started = flow.start()

    job = flow.job(started["job_id"])

    assert job["status"] == "pending"
    assert job["result"] is None
    assert job["error"] is None


def test_job_records_when_it_should_be_cleaned_up():
    flow = Flow(job_retention_days=3)

    started = flow.start()

    stored = flow.store.jobs[started["job_id"]]
    assert stored.expire_at - stored.created_at == timedelta(days=3)


def test_unsupported_content_type_is_refused(flow):
    response = flow.client.post("/v1/uploads", json={"content_type": "application/pdf"})

    assert response.status_code == 400
    assert "PNG, JPEG, WebP" in response.json()["detail"]
    assert flow.store.jobs == {}


def test_unknown_job_is_not_found(flow):
    assert flow.client.get("/v1/jobs/" + "0" * 32).status_code == 404
    assert flow.client.get("/v1/jobs/not-a-job-id").status_code == 404


# --- 알림을 받아 검출 -------------------------------------------------------


def test_uploaded_watermarked_image_ends_as_done_with_its_message(flow):
    started = flow.start()
    object_name = flow.upload(started, flow.marked_png(message=4242))

    response = flow.notify(object_name)

    assert response.status_code == 204
    job = flow.job(started["job_id"])
    assert job["status"] == "done"
    assert job["result"]["detected"] is True
    assert job["result"]["message"] == 4242
    assert job["result"]["image"] == {"width": 512, "height": 384}
    assert job["error"] is None


def test_uploaded_clean_image_ends_as_done_without_detection(flow):
    started = flow.start()
    object_name = flow.upload(started, encode(make_photo_like(seed=3)))

    flow.notify(object_name)

    job = flow.job(started["job_id"])
    assert job["status"] == "done"
    assert job["result"]["detected"] is False
    assert job["result"]["message"] is None


def test_upload_that_is_not_an_image_ends_as_failed(flow):
    started = flow.start()
    object_name = flow.upload(started, b"this is not an image")

    response = flow.notify(object_name)

    assert response.status_code == 204  # 다시 보내도 결과가 같으므로 Pub/Sub에 "받았다"고 답한다
    job = flow.job(started["job_id"])
    assert job["status"] == "failed"
    assert job["error"] == "이미지 파일을 읽을 수 없습니다"
    assert job["result"] is None


def test_too_small_image_ends_as_failed(flow):
    started = flow.start()
    object_name = flow.upload(started, encode(make_photo_like(seed=3, height=64, width=64)))

    flow.notify(object_name)

    job = flow.job(started["job_id"])
    assert job["status"] == "failed"
    assert "너무 작습니다" in job["error"]


def test_oversized_upload_ends_as_failed():
    flow = Flow(max_upload_bytes=1000)
    started = flow.start()
    object_name = flow.upload(started, b"x" * 1001)

    flow.notify(object_name)

    job = flow.job(started["job_id"])
    assert job["status"] == "failed"
    assert "너무 큽니다" in job["error"]


def test_notification_for_a_vanished_file_ends_as_failed(flow):
    started = flow.start()

    response = flow.notify(f"uploads/{started['job_id']}")

    assert response.status_code == 204
    assert flow.job(started["job_id"])["status"] == "failed"


def test_redelivered_notification_does_not_process_the_file_again(flow):
    started = flow.start()
    object_name = flow.upload(started, encode(make_photo_like(seed=3)))
    flow.notify(object_name)
    first = flow.job(started["job_id"])

    response = flow.notify(object_name)

    assert response.status_code == 204
    assert flow.storage.downloads == [object_name]  # 두 번째에는 내려받지 않았다
    assert flow.job(started["job_id"]) == first


def test_storage_outage_asks_pubsub_to_retry_and_keeps_the_job_pending(flow):
    started = flow.start()
    object_name = flow.upload(started, encode(make_photo_like(seed=3)))
    flow.storage.download_error = ConnectionError("storage is down")

    response = flow.notify(object_name)

    assert response.status_code == 500  # 2xx가 아니면 Pub/Sub이 나중에 다시 보낸다
    assert flow.job(started["job_id"])["status"] == "pending"

    flow.storage.download_error = None
    assert flow.notify(object_name).status_code == 204
    assert flow.job(started["job_id"])["status"] == "done"


@pytest.mark.parametrize(
    "object_name, bucket, event",
    [
        ("uploads/JOB", BUCKET, "OBJECT_DELETE"),  # 지워졌다는 알림
        ("uploads/JOB", "someone-elses-bucket", "OBJECT_FINALIZE"),  # 다른 버킷
        ("other/JOB", BUCKET, "OBJECT_FINALIZE"),  # 업로드 폴더가 아님
        ("uploads/" + "f" * 32, BUCKET, "OBJECT_FINALIZE"),  # 발급한 적 없는 작업
        ("uploads/../../etc/passwd", BUCKET, "OBJECT_FINALIZE"),  # 이름이 작업 ID 꼴이 아님
    ],
)
def test_irrelevant_notifications_are_acknowledged_and_ignored(flow, object_name, bucket, event):
    started = flow.start()
    flow.upload(started, encode(make_photo_like(seed=3)))

    response = flow.notify(object_name.replace("JOB", started["job_id"]), bucket=bucket, event=event)

    assert response.status_code == 204
    assert flow.storage.downloads == []
    assert flow.job(started["job_id"])["status"] == "pending"


def test_notification_without_an_object_name_is_acknowledged_and_ignored(flow):
    envelope = gcs_notification("uploads/x")
    del envelope["message"]["attributes"]["objectId"]

    response = flow.client.post("/internal/pubsub/push", json=envelope)

    assert response.status_code == 204


def test_notification_with_a_non_text_object_name_is_acknowledged_and_ignored(flow):
    envelope = gcs_notification("uploads/x")
    envelope["message"]["attributes"]["objectId"] = 12345

    response = flow.client.post("/internal/pubsub/push", json=envelope)

    assert response.status_code == 204  # 다시 받아도 처리할 수 없으니 재시도를 부르지 않는다


@pytest.mark.parametrize("body", [{}, {"message": "text"}, {"message": {"data": "x"}}, [1, 2]])
def test_request_that_is_not_a_pubsub_push_is_rejected(flow, body):
    response = flow.client.post("/internal/pubsub/push", json=body)

    assert response.status_code == 400


# --- 업로드 흐름이 꺼져 있을 때 ---------------------------------------------


def test_upload_endpoints_explain_themselves_when_no_bucket_is_configured():
    client = TestClient(create_app(Settings(secret_key="flow-test-key")))

    responses = [
        client.post("/v1/uploads", json={"content_type": "image/png"}),
        client.get("/v1/jobs/" + "0" * 32),
        client.post("/internal/pubsub/push", json=gcs_notification("uploads/" + "0" * 32)),
    ]

    assert [r.status_code for r in responses] == [503, 503, 503]
    assert "WM_UPLOAD_BUCKET" in responses[0].json()["detail"]
    assert client.get("/health").status_code == 200
