"""5단계: C2PA 정보(콘텐츠 자격 증명)를 읽고 서명을 검증한다.

실제 회사의 서명 인증서는 구할 수 없으므로, 테스트 안에서 시험용 CA와 서명 인증서를 만들어 이미지에 서명한다
(tests/c2pa_tools.py). "신뢰 목록에 있는 서명자"는 그 시험용 CA를 신뢰 목록으로 준 검증기로 확인한다.
"""
import hashlib
import io
import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import provenance
from app.c2pa_check import (
    LIST_C2PA,
    LIST_INTERIM,
    METHOD,
    TRUST_DIR,
    C2paVerifier,
    TrustList,
    bundled_trust_lists,
    sniff_mime,
    summarize,
)
from app.config import Settings
from app.main import _app_from_environment, create_app

from .c2pa_tools import AI_SOURCE, make_signer, sign_image
from .conftest import make_photo_like
from .fakes import FakeStorage, InMemoryJobStore
from .test_api import encode
from .test_upload_flow import BUCKET, gcs_notification

FORMATS = [(".png", "image/png"), (".jpg", "image/jpeg"), (".webp", "image/webp")]


@pytest.fixture(scope="module")
def signer():
    return make_signer()


@pytest.fixture(scope="module")
def stranger():
    """검증기가 모르는 다른 발급자."""
    return make_signer("다른 회사")


@pytest.fixture(scope="module")
def png() -> bytes:
    return encode(make_photo_like(seed=5))


@pytest.fixture(scope="module")
def signed_png(png, signer) -> bytes:
    return sign_image(png, "image/png", signer)


@pytest.fixture(scope="module")
def knows_signer(signer) -> C2paVerifier:
    """시험용 CA를 공식 목록 자리에 넣은 검증기."""
    return C2paVerifier([TrustList(LIST_C2PA, signer.ca_pem)])


# --- 네 가지 판정 ----------------------------------------------------------------


@pytest.mark.parametrize(("ext", "mime"), FORMATS)
def test_image_without_c2pa_is_reported_as_none(knows_signer, ext, mime):
    data = encode(make_photo_like(seed=5), ext)

    assert sniff_mime(data) == mime
    assert knows_signer.check(data) == {"status": "none", "method": METHOD}


@pytest.mark.parametrize(("ext", "mime"), FORMATS)
def test_signature_by_a_listed_signer_is_trusted(knows_signer, signer, ext, mime):
    signed = sign_image(encode(make_photo_like(seed=5), ext), mime, signer)

    report = knows_signer.check(signed)

    assert report["status"] == "trusted"
    assert report["trust_list"] == LIST_C2PA
    assert report["issues"] == []


def test_signature_by_an_unknown_signer_is_valid_but_not_trusted(signed_png, stranger):
    # 서명과 내용은 맞는다. 그러나 누구나 인증서를 만들어 서명할 수 있으므로 "믿을 수 있다"와는 구분한다.
    verifier = C2paVerifier([TrustList(LIST_C2PA, stranger.ca_pem), TrustList(LIST_INTERIM, stranger.ca_pem)])

    report = verifier.check(signed_png)

    assert report["status"] == "valid"
    assert report["trust_list"] is None
    assert report["issues"] == []  # "서명자를 모른다"는 문제 목록이 아니라 상태로 알린다


def test_image_changed_after_signing_is_invalid(knows_signer, signed_png):
    changed = bytearray(signed_png)
    changed[signed_png.rindex(b"IDAT") + 2000] ^= 0xFF  # 화소 자료 한 바이트를 뒤집는다

    report = knows_signer.check(bytes(changed))

    assert report["status"] == "invalid"
    assert [issue["code"] for issue in report["issues"]] == ["assertion.dataHash.mismatch"]
    # 누가 서명했다고 적혀 있는지는 그대로 보여 준다. 판정이 "실패"일 뿐이다.
    assert report["signer"]["issuer"] == "시험용 서명 회사"


def test_damaged_record_is_invalid_not_a_server_error(knows_signer, signed_png):
    damaged = bytearray(signed_png)
    damaged[signed_png.index(b"c2pa.claim") + 40] ^= 0xFF  # 서명된 기록(claim) 안쪽을 깨뜨린다

    report = knows_signer.check(bytes(damaged))

    assert report["status"] == "invalid"
    assert [issue["code"] for issue in report["issues"]] == ["manifest.unreadable"]


# --- 신뢰 목록 --------------------------------------------------------------------


def test_signer_only_on_the_interim_list_is_reported_with_that_list(signed_png, signer, stranger):
    verifier = C2paVerifier([TrustList(LIST_C2PA, stranger.ca_pem), TrustList(LIST_INTERIM, signer.ca_pem)])

    report = verifier.check(signed_png)

    assert (report["status"], report["trust_list"]) == ("trusted", LIST_INTERIM)


def test_signer_on_both_lists_is_reported_with_the_official_list(signed_png, signer):
    verifier = C2paVerifier([TrustList(LIST_C2PA, signer.ca_pem), TrustList(LIST_INTERIM, signer.ca_pem)])

    assert verifier.check(signed_png)["trust_list"] == LIST_C2PA


def test_signing_certificate_itself_can_be_listed(signed_png, signer, stranger):
    # 임시 목록에는 발급자가 아니라 서명 인증서 자체를 올린 것도 있다(interim-allowed.pem).
    verifier = C2paVerifier([TrustList(LIST_INTERIM, stranger.ca_pem, allowed=signer.leaf_pem)])

    report = verifier.check(signed_png)

    assert (report["status"], report["trust_list"]) == ("trusted", LIST_INTERIM)


def test_timestamp_authority_list_does_not_make_a_signer_trusted(signed_png, signer, stranger):
    # 타임스탬프 기관의 목록은 서명 시각을 따질 때만 쓰인다. 거기 있다고 서명자로 믿어서는 안 된다.
    verifier = C2paVerifier([TrustList(LIST_C2PA, stranger.ca_pem, tsa_anchors=signer.ca_pem)])

    assert verifier.check(signed_png)["status"] == "valid"


def test_without_any_trust_list_the_best_result_is_valid(signed_png):
    assert C2paVerifier().check(signed_png)["status"] == "valid"


def test_bundled_trust_lists_load_and_do_not_trust_a_made_up_signer(signed_png, png):
    official, interim = bundled_trust_lists()
    verifier = C2paVerifier([official, interim])

    assert (official.name, interim.name) == (LIST_C2PA, LIST_INTERIM)
    assert official.anchors.count("BEGIN CERTIFICATE") > 10
    assert official.tsa_anchors.count("BEGIN CERTIFICATE") > 10
    assert interim.allowed.count("BEGIN CERTIFICATE") > 10
    assert verifier.check(signed_png)["status"] == "valid"
    assert verifier.check(png)["status"] == "none"


def test_bundled_trust_files_match_the_checksums_written_beside_them():
    # 신뢰 목록은 "누구를 믿을지"를 정하는 파일이다. 받아 온 그대로인지 적어 둔 값과 맞춰 본다.
    notes = (TRUST_DIR / "README.md").read_text(encoding="utf-8")
    files = sorted(path for path in TRUST_DIR.iterdir() if path.name != "README.md")

    assert len(files) == 5
    for path in files:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert re.search(rf"{re.escape(path.name)}.*{digest}", notes), path.name


def test_sample_image_in_the_repository_carries_a_record_made_by_other_software():
    # samples/sample.jpg에는 그 파일을 만든 도구가 붙인 C2PA 기록이 들어 있다. 시험용 도구가 아니라
    # 다른 소프트웨어가 서명한 실제 파일도 읽고 검증할 수 있는지를 이 파일로 본다.
    sample = (TRUST_DIR.parent.parent / "samples" / "sample.jpg").read_bytes()

    report = C2paVerifier(bundled_trust_lists()).check(sample)

    assert report["status"] in ("valid", "trusted")  # 서명과 내용이 맞는다. 신뢰 목록에 있는지는 목록에 달렸다
    assert report["issues"] == []
    assert report["signer"]["issuer"] and report["claim_generator"]
    assert report["ingredient_count"] == 1


# --- 기록에서 읽어 내는 것 ----------------------------------------------------------


def test_report_tells_who_signed_with_what_and_whether_ai_is_declared(knows_signer, signed_png):
    report = knows_signer.check(signed_png)

    assert report["signer"] == {
        "issuer": "시험용 서명 회사",
        "common_name": "시험용 서명 회사 서명 인증서",
        "algorithm": "Es256",
        "signed_at": None,  # 타임스탬프 기관을 거치지 않고 서명했다
    }
    assert report["claim_generator"] == "시험용 생성 도구 1.0"
    assert report["title"] == "시험 이미지"
    assert report["actions"] == ["c2pa.created"]
    assert report["digital_source_types"] == ["trainedAlgorithmicMedia"]
    assert report["ai_generated"] is True
    assert report["ingredient_count"] == 0
    assert report["manifest_count"] == 1
    assert report["method"] == METHOD


def test_camera_capture_is_not_reported_as_ai_generated(knows_signer, png, signer):
    signed = sign_image(
        png, "image/png", signer, source_type="http://cv.iptc.org/newscodes/digitalsourcetype/digitalCapture"
    )

    report = knows_signer.check(signed)

    assert report["digital_source_types"] == ["digitalCapture"]
    assert report["ai_generated"] is False


def test_text_written_by_the_file_maker_is_cleaned_and_cut(knows_signer, png, signer):
    # 도구 이름과 제목은 파일을 만든 쪽이 마음대로 적는 글자다. 제어 문자를 빼고 길이를 자른다.
    signed = sign_image(png, "image/png", signer, generator="도구\u202e\x07이름" + "가" * 500, title="<b>제목</b>\n둘째 줄")

    report = knows_signer.check(signed)

    assert report["claim_generator"].startswith("도구이름가")
    assert len(report["claim_generator"]) == 200 and report["claim_generator"].endswith("…")
    assert report["title"] == "<b>제목</b>둘째 줄"  # 태그는 그냥 글자로 둔다. 화면이 textContent로만 넣는다


def test_summary_survives_a_record_of_unexpected_shape():
    # 라이브러리가 준 값의 모양이 달라져도(버전이 바뀌거나, 파일이 이상한 값을 담거나) 죽지 않는다.
    odd = {
        "active_manifest": "m",
        "manifests": {"m": {"assertions": "아님", "signature_info": [1, 2], "claim_generator_info": {}, "title": 7}},
        "validation_results": {"activeManifest": {"failure": [{"code": 3}, "x", {"code": "claimSignature.mismatch"}]}},
        "validation_state": "새로운 값",
    }

    report = summarize(odd)

    assert report["status"] == "invalid"  # 모르는 판정은 안전한 쪽으로 본다
    assert report["issues"] == [{"code": "claimSignature.mismatch", "explanation": None}]
    assert report["signer"] == {"issuer": None, "common_name": None, "algorithm": None, "signed_at": None}
    assert summarize({})["status"] == "invalid"


# --- 확인하지 못하는 경우 -----------------------------------------------------------


def test_record_kept_at_a_remote_address_is_not_fetched(knows_signer, png, signer):
    # 기록을 파일 밖 주소에 두는 방식도 있다. 올린 파일이 서버에게 "이 주소로 요청하라"고 시킬 수 없게, 받으러 가지 않는다.
    # (.invalid는 존재할 수 없는 주소다. 받으러 갔다면 다른 오류가 났을 것이다.)
    signed = sign_image(png, "image/png", signer, remote_url="https://c2pa.invalid/manifest.c2pa")

    report = knows_signer.check(signed)

    assert report == {"status": "unavailable", "reason": "remote_manifest", "method": METHOD}
    assert "c2pa.invalid" not in str(report)


def test_bytes_that_are_not_a_supported_image_are_unavailable(knows_signer):
    assert knows_signer.check(b"GIF89a" + b"\x00" * 64)["status"] == "unavailable"


def test_failure_inside_the_checker_never_breaks_the_caller():
    class Broken:
        def check(self, data: bytes) -> dict:
            raise RuntimeError("파서가 죽었다")

    assert provenance.checked(Broken(), b"x") == {"status": "unavailable"}
    assert provenance.checked(None, b"x") is None


# --- 검출 API ---------------------------------------------------------------------


def client_with(checker) -> TestClient:
    return TestClient(create_app(Settings(secret_key="c2pa-test-key"), c2pa_checker=checker))


def detect(client: TestClient, data: bytes, mime: str = "image/png") -> dict:
    response = client.post("/v1/detect", files={"image": ("image", data, mime)})
    assert response.status_code == 200, response.text
    return response.json()


def test_detect_returns_c2pa_beside_the_watermark_result(knows_signer, signed_png):
    body = detect(client_with(knows_signer), signed_png)

    assert body["detected"] is False  # 워터마크는 넣지 않았다
    assert body["image"] == {"width": 512, "height": 384}
    assert body["c2pa"]["status"] == "trusted"
    assert body["c2pa"]["ai_generated"] is True


def test_detect_reports_an_unsigned_image_as_having_no_c2pa(knows_signer, png):
    assert detect(client_with(knows_signer), png)["c2pa"] == {"status": "none", "method": METHOD}


def test_watermark_and_c2pa_are_checked_independently(knows_signer, png, signer):
    # 워터마크를 넣은 "다음에" 서명해야 한다. 서명한 뒤에 화소를 바꾸면 서명이 깨지기 때문이다.
    client = client_with(knows_signer)
    marked = client.post("/v1/embed", files={"image": ("in.png", png, "image/png")}, data={"message": "777"}).content

    body = detect(client, sign_image(marked, "image/png", signer))

    assert (body["detected"], body["message"]) == (True, 777)
    assert body["c2pa"]["status"] == "trusted"


def test_saving_the_image_again_drops_c2pa_but_keeps_the_watermark(knows_signer, png, signer):
    # C2PA는 파일에 덧붙인 기록이라, 화소만 꺼내 다시 저장하면(캡처, 메신저 전송, 재인코딩) 통째로 사라진다.
    client = client_with(knows_signer)
    marked = client.post("/v1/embed", files={"image": ("in.png", png, "image/png")}, data={"message": "777"}).content
    signed = sign_image(marked, "image/png", signer)
    resaved = io.BytesIO()
    Image.open(io.BytesIO(signed)).save(resaved, format="PNG")

    body = detect(client, resaved.getvalue())

    assert (body["detected"], body["message"]) == (True, 777)
    assert body["c2pa"]["status"] == "none"


def test_detect_still_answers_when_the_c2pa_check_fails(png):
    class Broken:
        def check(self, data: bytes) -> dict:
            raise RuntimeError("파서가 죽었다")

    body = detect(client_with(Broken()), png)

    assert body["detected"] is False
    assert body["c2pa"] == {"status": "unavailable"}


def test_detect_has_no_c2pa_field_when_the_check_is_not_configured(png):
    assert "c2pa" not in detect(client_with(None), png)


def test_checker_receives_the_file_as_uploaded(png):
    # C2PA는 화소가 아니라 파일에 붙어 있다. 풀어 낸 화소가 아니라 받은 바이트가 그대로 넘어가야 한다.
    seen = []

    class Recorder:
        def check(self, data: bytes) -> dict:
            seen.append(data)
            return {"status": "none"}

    detect(client_with(Recorder()), png)

    assert seen == [png]


def test_rejected_upload_is_not_handed_to_the_c2pa_check():
    seen = []

    class Recorder:
        def check(self, data: bytes) -> dict:
            seen.append(data)
            return {"status": "none"}

    response = client_with(Recorder()).post("/v1/detect", files={"image": ("x.png", b"not an image", "image/png")})

    assert response.status_code == 400
    assert seen == []


# --- 업로드 흐름 (버킷 → Pub/Sub → 워커) ------------------------------------------


def run_upload_flow(checker, data: bytes) -> dict:
    store, storage = InMemoryJobStore(), FakeStorage(BUCKET)
    settings = Settings(secret_key="c2pa-test-key", upload_bucket=BUCKET)
    client = TestClient(create_app(settings, job_store=store, upload_storage=storage, c2pa_checker=checker))
    job_id = client.post("/v1/uploads", json={"content_type": "image/png"}).json()["job_id"]
    storage.objects[f"uploads/{job_id}"] = data

    assert client.post("/internal/pubsub/push", json=gcs_notification(f"uploads/{job_id}")).status_code == 204
    return client.get(f"/v1/jobs/{job_id}").json()


def test_upload_flow_stores_c2pa_with_the_job_result(knows_signer, signed_png):
    job = run_upload_flow(knows_signer, signed_png)

    assert job["status"] == "done"
    assert job["result"]["detected"] is False
    assert job["result"]["c2pa"]["status"] == "trusted"
    assert job["result"]["c2pa"]["signer"]["issuer"] == "시험용 서명 회사"


def test_upload_flow_finishes_the_job_when_the_c2pa_check_fails(png):
    class Broken:
        def check(self, data: bytes) -> dict:
            raise RuntimeError("파서가 죽었다")

    job = run_upload_flow(Broken(), png)

    assert job["status"] == "done"
    assert job["result"]["c2pa"] == {"status": "unavailable"}


def test_upload_flow_has_no_c2pa_field_when_the_check_is_not_configured(png):
    assert "c2pa" not in run_upload_flow(None, png)["result"]


# --- 서버가 실제로 뜰 때 -----------------------------------------------------------


def test_real_server_checks_c2pa_with_the_bundled_lists_by_default(monkeypatch, signed_png):
    for name in ("WM_C2PA", "WM_UPLOAD_BUCKET", "K_SERVICE", "WM_ROLE"):
        monkeypatch.delenv(name, raising=False)

    body = detect(TestClient(_app_from_environment()), signed_png)

    # 시험용 서명자는 실제 신뢰 목록에 없으므로 "서명은 맞지만 서명자를 모른다"가 나와야 한다.
    assert body["c2pa"]["status"] == "valid"
    assert body["c2pa"]["digital_source_types"] == [AI_SOURCE.rsplit("/", 1)[-1]]


def test_real_server_can_switch_the_c2pa_check_off(monkeypatch, signed_png):
    for name in ("WM_UPLOAD_BUCKET", "K_SERVICE", "WM_ROLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WM_C2PA", "off")

    assert "c2pa" not in detect(TestClient(_app_from_environment()), signed_png)
