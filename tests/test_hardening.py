"""3단계: 공개된 서비스에서 지켜져야 하는 것들을 API 수준에서 확인한다.

    삽입(/v1/embed)은 키를 설정했으면 API 키가 있어야 한다 (6단계부터: 설정하지 않으면 누구나 쓸 수 있다)
    삽입은 하루 상한까지만 (6단계)
    push(/internal/pubsub/push)는 우리 구독의 토큰이 있어야 한다
    한 주소가 너무 많이 부르면 429
    업로드 주소는 하루 상한까지만
    Cloud Run 위에서는 설정이 빠지면 열지 않고 닫는다
    역할(WM_ROLE)에 따라 경로가 나뉜다
"""
import logging

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError, Settings
from app.main import create_app

from .conftest import make_photo_like
from .fakes import FakePushVerifier, FakeStorage, InMemoryDailyQuota, InMemoryJobStore
from .test_api import encode
from .test_upload_flow import BUCKET, gcs_notification

API_KEY = "embed-key-for-tests"
PUSH_TOKEN = "Bearer pubsub-token"


def make(*, verifier: FakePushVerifier | None = None, quota: InMemoryDailyQuota | None = None, **overrides):
    """(클라이언트, 저장소, 버킷)을 만든다. 업로드 흐름은 켜 둔다."""
    settings = Settings(secret_key="hardening-test-key", upload_bucket=BUCKET, **overrides)
    store, storage = InMemoryJobStore(), FakeStorage(BUCKET)
    app = create_app(settings, job_store=store, upload_storage=storage, push_verifier=verifier, daily_quota=quota)
    return TestClient(app, raise_server_exceptions=False), store, storage


@pytest.fixture(scope="module")
def photo_png() -> bytes:
    return encode(make_photo_like(seed=5))


def embed(client: TestClient, photo_png: bytes, **kwargs):
    return client.post("/v1/embed", files={"image": ("in.png", photo_png, "image/png")}, **kwargs)


def events(caplog) -> list[str]:
    return [record.fields["event"] for record in caplog.records if hasattr(record, "fields")]


# --- 삽입은 API 키가 있어야 한다 ---------------------------------------------


def test_embed_without_api_key_is_rejected(photo_png):
    client, _, _ = make(embed_api_key=API_KEY)

    response = embed(client, photo_png)

    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/json")  # 이미지가 나가지 않았다


def test_embed_with_wrong_api_key_is_rejected_and_logged(photo_png, caplog):
    client, _, _ = make(embed_api_key=API_KEY)

    with caplog.at_level(logging.WARNING, logger="watermark"):
        response = embed(client, photo_png, headers={"X-API-Key": "guess"})

    assert response.status_code == 401
    assert "embed_denied" in events(caplog)
    assert "guess" not in caplog.text and API_KEY not in caplog.text  # 키는 로그에 남기지 않는다


def test_embed_with_api_key_works_and_result_is_detected(photo_png):
    client, _, _ = make(embed_api_key=API_KEY)

    marked = embed(client, photo_png, headers={"X-API-Key": API_KEY}, data={"message": "77"})
    assert marked.status_code == 200

    detected = client.post("/v1/detect", files={"image": ("m.png", marked.content, "image/png")}).json()
    assert (detected["detected"], detected["message"]) == (True, 77)


def test_detect_does_not_need_an_api_key(photo_png):
    client, _, _ = make(embed_api_key=API_KEY)

    response = client.post("/v1/detect", files={"image": ("in.png", photo_png, "image/png")})

    assert response.status_code == 200


def test_embed_is_open_in_local_development_without_a_key(photo_png):
    client, _, _ = make()

    assert embed(client, photo_png).status_code == 200


def test_embed_is_open_on_cloud_run_too_when_no_key_is_configured(photo_png):
    # 6단계에서 바뀐 것: 전에는 Cloud Run에서 키가 없으면 503으로 닫았다. 지금은 키를 설정하지 않으면 누구나 넣을 수 있다.
    client, _, _ = make(on_cloud_run=True)

    assert embed(client, photo_png).status_code == 200
    assert embed(client, photo_png, headers={"X-API-Key": "anything"}).status_code == 200


# --- 삽입의 하루 상한 (6단계) ------------------------------------------------


def test_open_embed_ignores_a_key_header(photo_png):
    client, _, _ = make()  # 키를 뗀 서버에 옛 명령이 키를 실어 보내도 그대로 받는다

    assert embed(client, photo_png, headers={"X-API-Key": "left-over-key"}).status_code == 200


def test_embed_stops_at_the_daily_limit(photo_png, caplog):
    client, _, _ = make(quota=InMemoryDailyQuota(), daily_embed_limit=2)

    with caplog.at_level(logging.WARNING, logger="watermark"):
        responses = [embed(client, photo_png) for _ in range(3)]

    assert [response.status_code for response in responses] == [200, 200, 429]
    refused = responses[-1]
    assert refused.headers["content-type"].startswith("application/json")  # 이미지가 나가지 않았다
    assert 0 < int(refused.headers["Retry-After"]) <= 24 * 3600 + 1
    assert "2번" in refused.json()["detail"]  # 화면이 이 문장을 그대로 보여 준다
    assert "embed_quota_exhausted" in events(caplog)


def test_daily_embed_limit_counts_every_address_together(photo_png):
    client, _, _ = make(quota=InMemoryDailyQuota(), daily_embed_limit=2)

    statuses = [
        embed(client, photo_png, headers={"X-Forwarded-For": f"203.0.113.{n}"}).status_code for n in range(3)
    ]

    assert statuses == [200, 200, 429]


def test_daily_embed_limit_is_ten_unless_configured(photo_png):
    client, _, _ = make(quota=InMemoryDailyQuota(), rate_limit_per_minute=0)

    statuses = [embed(client, photo_png).status_code for _ in range(11)]

    assert statuses == [200] * 10 + [429]


def test_rejected_images_do_not_use_up_the_daily_embed_limit(photo_png):
    quota = InMemoryDailyQuota()
    client, _, _ = make(quota=quota, daily_embed_limit=1)
    not_an_image = {"image": ("x.png", b"not an image", "image/png")}

    assert [client.post("/v1/embed", files=not_an_image).status_code for _ in range(3)] == [400, 400, 400]
    assert client.post("/v1/embed", files={"image": ("in.png", photo_png, "image/png")}, data={"message": "70000"}).status_code == 422
    assert quota.counts == {}
    assert embed(client, photo_png).status_code == 200


def test_images_too_small_to_mark_do_not_use_up_the_daily_embed_limit(photo_png):
    quota = InMemoryDailyQuota()
    client, _, _ = make(quota=quota, daily_embed_limit=1)
    tiny = encode(make_photo_like(seed=2, height=64, width=64))  # 읽히기는 하지만 워터마크를 담기에는 작다

    assert client.post("/v1/embed", files={"image": ("tiny.png", tiny, "image/png")}).status_code == 400
    assert quota.counts == {}
    assert embed(client, photo_png).status_code == 200


def test_requests_refused_for_the_key_do_not_use_up_the_daily_embed_limit(photo_png):
    quota = InMemoryDailyQuota()
    client, _, _ = make(quota=quota, daily_embed_limit=1, embed_api_key=API_KEY)

    assert embed(client, photo_png, headers={"X-API-Key": "guess"}).status_code == 401
    assert quota.counts == {}
    assert embed(client, photo_png, headers={"X-API-Key": API_KEY}).status_code == 200
    assert embed(client, photo_png, headers={"X-API-Key": API_KEY}).status_code == 429  # 키가 있어도 상한은 같다


def test_zero_disables_the_daily_embed_limit(photo_png):
    quota = InMemoryDailyQuota()
    client, _, _ = make(quota=quota, daily_embed_limit=0, rate_limit_per_minute=0)

    assert all(embed(client, photo_png).status_code == 200 for _ in range(3))
    assert quota.counts == {}


def test_embeds_and_uploads_are_counted_separately(photo_png):
    quota = InMemoryDailyQuota()
    client, _, _ = make(quota=quota, daily_embed_limit=1, daily_upload_limit=1)

    assert embed(client, photo_png).status_code == 200
    assert client.post("/v1/uploads", json={"content_type": "image/png"}).status_code == 201

    assert sorted(name for name, _day in quota.counts) == ["embeds", "uploads"]
    assert embed(client, photo_png).status_code == 429
    assert client.post("/v1/uploads", json={"content_type": "image/png"}).status_code == 429


def test_daily_embed_limit_holds_without_a_shared_counter(photo_png):
    # 업로드 흐름을 켜지 않은 서버(로컬, 1단계 구성)에는 Firestore가 없다. 그때는 서버가 메모리에 센다.
    client = TestClient(create_app(Settings(secret_key="hardening-test-key", daily_embed_limit=1)))

    assert embed(client, photo_png).status_code == 200
    assert embed(client, photo_png).status_code == 429


def test_detect_is_not_stopped_by_the_daily_embed_limit(photo_png):
    client, _, _ = make(quota=InMemoryDailyQuota(), daily_embed_limit=1)
    assert embed(client, photo_png).status_code == 200
    assert embed(client, photo_png).status_code == 429

    assert client.post("/v1/detect", files={"image": ("in.png", photo_png, "image/png")}).status_code == 200


# --- push는 우리 구독의 토큰이 있어야 한다 -----------------------------------


def pending_upload(client: TestClient, storage: FakeStorage, data: bytes) -> tuple[str, str]:
    job_id = client.post("/v1/uploads", json={"content_type": "image/png"}).json()["job_id"]
    object_name = f"uploads/{job_id}"
    storage.objects[object_name] = data
    return job_id, object_name


def test_push_without_token_is_rejected_and_nothing_is_processed(photo_png, caplog):
    client, store, storage = make(verifier=FakePushVerifier(PUSH_TOKEN))
    job_id, object_name = pending_upload(client, storage, photo_png)

    with caplog.at_level(logging.WARNING, logger="watermark"):
        response = client.post("/internal/pubsub/push", json=gcs_notification(object_name))

    assert response.status_code == 401
    assert storage.downloads == []
    assert store.jobs[job_id].status == "pending"
    assert "push_denied" in events(caplog)


def test_push_with_wrong_token_is_rejected_without_saying_why(photo_png):
    client, _, storage = make(verifier=FakePushVerifier(PUSH_TOKEN))
    _, object_name = pending_upload(client, storage, photo_png)

    response = client.post(
        "/internal/pubsub/push", json=gcs_notification(object_name), headers={"Authorization": "Bearer forged"}
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "인증에 실패했습니다"}  # 거절 이유는 로그에만 남는다


def test_push_with_our_token_is_processed(photo_png):
    client, store, storage = make(verifier=FakePushVerifier(PUSH_TOKEN))
    job_id, object_name = pending_upload(client, storage, photo_png)

    response = client.post(
        "/internal/pubsub/push", json=gcs_notification(object_name), headers={"Authorization": PUSH_TOKEN}
    )

    assert response.status_code == 204
    assert store.jobs[job_id].status == "done"


def test_push_is_open_in_local_development_without_a_verifier(photo_png):
    client, store, storage = make()  # 에뮬레이터는 토큰을 붙이지 않는다
    job_id, object_name = pending_upload(client, storage, photo_png)

    assert client.post("/internal/pubsub/push", json=gcs_notification(object_name)).status_code == 204
    assert store.jobs[job_id].status == "done"


def test_push_is_closed_on_cloud_run_until_verification_is_configured(photo_png, caplog):
    client, store, storage = make(on_cloud_run=True)
    job_id, object_name = pending_upload(client, storage, photo_png)

    with caplog.at_level(logging.ERROR, logger="watermark"):
        response = client.post("/internal/pubsub/push", json=gcs_notification(object_name))

    assert response.status_code == 503
    assert store.jobs[job_id].status == "pending"
    assert "push_auth_not_configured" in events(caplog)


# --- 호출 제한 ---------------------------------------------------------------


def test_too_many_requests_from_one_address_get_429_with_retry_after(caplog):
    client, _, _ = make(rate_limit_per_minute=3)
    headers = {"X-Forwarded-For": "203.0.113.7"}
    bad_file = {"image": ("x.png", b"not an image", "image/png")}

    with caplog.at_level(logging.WARNING, logger="watermark"):
        statuses = [client.post("/v1/detect", files=bad_file, headers=headers).status_code for _ in range(5)]

    assert statuses == [400, 400, 400, 429, 429]  # 거절된 요청도 횟수에 든다
    limited = client.post("/v1/detect", files=bad_file, headers=headers)
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    assert "rate_limited" in events(caplog)


def test_another_address_is_not_affected_by_the_first_ones_limit():
    client, _, _ = make(rate_limit_per_minute=1)
    bad_file = {"image": ("x.png", b"not an image", "image/png")}
    client.post("/v1/detect", files=bad_file, headers={"X-Forwarded-For": "203.0.113.7"})

    blocked = client.post("/v1/detect", files=bad_file, headers={"X-Forwarded-For": "203.0.113.7"})
    other = client.post("/v1/detect", files=bad_file, headers={"X-Forwarded-For": "198.51.100.9"})

    assert (blocked.status_code, other.status_code) == (429, 400)


def test_forged_forwarded_header_does_not_get_around_the_limit():
    client, _, _ = make(rate_limit_per_minute=1)
    bad_file = {"image": ("x.png", b"not an image", "image/png")}
    client.post("/v1/detect", files=bad_file, headers={"X-Forwarded-For": "203.0.113.7"})

    # 보내는 쪽이 앞에 가짜 주소를 써넣어도, 프록시가 붙인 맨 뒤 주소는 그대로다.
    response = client.post("/v1/detect", files=bad_file, headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.7"})

    assert response.status_code == 429


def test_embed_detect_and_upload_start_share_one_limit(photo_png):
    client, _, _ = make(rate_limit_per_minute=2)
    assert embed(client, photo_png).status_code == 200
    assert client.post("/v1/uploads", json={"content_type": "image/png"}).status_code == 201

    response = client.post("/v1/detect", files={"image": ("in.png", photo_png, "image/png")})

    assert response.status_code == 429


def test_wrong_key_attempts_on_embed_are_also_limited(photo_png):
    client, _, _ = make(embed_api_key=API_KEY, rate_limit_per_minute=2)

    statuses = [embed(client, photo_png, headers={"X-API-Key": f"guess-{n}"}).status_code for n in range(4)]

    assert statuses == [401, 401, 429, 429]


def test_result_lookups_have_their_own_larger_limit():
    client, _, _ = make(rate_limit_per_minute=1, read_rate_limit_per_minute=3)
    job_id = client.post("/v1/uploads", json={"content_type": "image/png"}).json()["job_id"]

    statuses = [client.get(f"/v1/jobs/{job_id}").status_code for _ in range(4)]

    assert statuses == [200, 200, 200, 429]


def test_health_and_push_are_not_rate_limited(photo_png):
    client, _, storage = make(rate_limit_per_minute=1, read_rate_limit_per_minute=1)
    _, object_name = pending_upload(client, storage, photo_png)

    assert all(client.get("/health").status_code == 200 for _ in range(5))
    pushes = [client.post("/internal/pubsub/push", json=gcs_notification(object_name)) for _ in range(3)]
    assert [response.status_code for response in pushes] == [204, 204, 204]


def test_zero_disables_the_rate_limit():
    client, _, _ = make(rate_limit_per_minute=0)
    bad_file = {"image": ("x.png", b"not an image", "image/png")}

    assert all(client.post("/v1/detect", files=bad_file).status_code == 400 for _ in range(40))


# --- 업로드 주소의 하루 상한 -------------------------------------------------


def test_upload_urls_stop_at_the_daily_limit(caplog):
    client, store, storage = make(quota=InMemoryDailyQuota(), daily_upload_limit=2)
    start = lambda: client.post("/v1/uploads", json={"content_type": "image/png"})  # noqa: E731

    with caplog.at_level(logging.WARNING, logger="watermark"):
        statuses = [start().status_code for _ in range(3)]

    assert statuses == [201, 201, 429]
    assert len(storage.issued) == 2 and len(store.jobs) == 2  # 세 번째는 주소도 작업도 만들지 않았다
    assert int(start().headers["Retry-After"]) <= 24 * 3600 + 1
    assert "upload_quota_exhausted" in events(caplog)


def test_upload_urls_stop_at_ten_a_day_unless_configured():
    # 6단계에서 기본값을 500에서 10으로 줄였다.
    client, _, _ = make(quota=InMemoryDailyQuota(), rate_limit_per_minute=0)

    statuses = [client.post("/v1/uploads", json={"content_type": "image/png"}).status_code for _ in range(11)]

    assert statuses == [201] * 10 + [429]


def test_rejected_upload_request_does_not_use_up_the_daily_limit():
    quota = InMemoryDailyQuota()
    client, _, _ = make(quota=quota, daily_upload_limit=1)

    assert client.post("/v1/uploads", json={"content_type": "application/pdf"}).status_code == 400
    assert client.post("/v1/uploads", json={"content_type": "image/png"}).status_code == 201


def test_zero_disables_the_daily_limit():
    client, _, _ = make(quota=InMemoryDailyQuota(), daily_upload_limit=0, rate_limit_per_minute=0)

    assert all(client.post("/v1/uploads", json={"content_type": "image/png"}).status_code == 201 for _ in range(5))


# --- Cloud Run 위에서는 닫아 두는 쪽이 기본 ----------------------------------


def test_server_refuses_to_start_on_cloud_run_with_the_development_key():
    with pytest.raises(ConfigError, match="WM_SECRET_KEY"):
        create_app(Settings(on_cloud_run=True))


def test_server_starts_locally_with_the_development_key():
    create_app(Settings())  # 예외가 나지 않는다


def test_server_refuses_half_configured_push_verification():
    with pytest.raises(ConfigError, match="WM_PUSH_AUDIENCE"):
        create_app(Settings(secret_key="k", push_service_account="sa@p.iam.gserviceaccount.com"))


# --- 역할 나누기 -------------------------------------------------------------


def paths(client: TestClient) -> set[str]:
    return set(client.get("/openapi.json").json()["paths"])


def test_default_role_serves_everything():
    client, _, _ = make()

    assert paths(client) == {
        "/health", "/v1/embed", "/v1/detect", "/v1/uploads", "/v1/jobs/{job_id}", "/internal/pubsub/push",
        "/v1/site-config",  # 4단계: 화면이 읽는 한도
    }


def test_api_role_does_not_expose_the_push_endpoint(photo_png):
    client, _, _ = make(role="api")

    assert paths(client) == {
        "/health", "/v1/embed", "/v1/detect", "/v1/uploads", "/v1/jobs/{job_id}", "/v1/site-config"
    }
    assert client.post("/internal/pubsub/push", json=gcs_notification("uploads/" + "0" * 32)).status_code == 404


def test_worker_role_only_takes_push_requests(photo_png):
    client, _, _ = make(role="worker")

    assert paths(client) == {"/health", "/internal/pubsub/push"}
    assert embed(client, photo_png).status_code == 404
    assert client.post("/v1/uploads", json={"content_type": "image/png"}).status_code == 404


def test_unknown_role_is_refused():
    with pytest.raises(ConfigError, match="WM_ROLE"):
        create_app(Settings(secret_key="k", role="admin"))
