"""4단계: 사용자 화면이 제대로 나가는지 확인한다.

    첫 화면(/)은 API 문서가 아니라 이미지를 올리는 화면이다
    화면이 쓰는 파일(/static/...)이 모두 나간다
    화면 응답에 보안 헤더(CSP 등)가 붙고, 그 CSP로 화면이 실제로 돌 수 있다
    화면용 설정(/v1/site-config)에는 한도만 있고 비밀은 없다
    워커 역할로 띄우면 화면이 없다
    화면의 스크립트는 실제로 있는 경로만 부른다

화면 안의 동작(올리기 → 기다리기 → 결과)은 tests/js/의 자바스크립트 테스트가 확인한다.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError, Settings
from app.main import create_app
from app.site import STATIC_DIR

from .fakes import FakeStorage, InMemoryJobStore

SECRET_KEY = "site-test-secret-key-do-not-leak"
EMBED_KEY = "site-test-embed-key-do-not-leak"
REPO = Path(__file__).resolve().parent.parent


def make(*, upload_flow: bool = False, **overrides) -> TestClient:
    if upload_flow:
        overrides.setdefault("upload_bucket", "test-bucket")
        backends = {"job_store": InMemoryJobStore(), "upload_storage": FakeStorage("test-bucket")}
    else:
        backends = {}
    settings = Settings(secret_key=SECRET_KEY, embed_api_key=EMBED_KEY, **overrides)
    return TestClient(create_app(settings, **backends))


@pytest.fixture(scope="module")
def client() -> TestClient:
    return make()


def asset_paths(html: str) -> list[str]:
    return re.findall(r'(?:src|href)="(/static/[^"]+)"', html)


def csp_of(response) -> dict[str, str]:
    """`Content-Security-Policy` 헤더를 {지시어: 값} 으로 나눈다."""
    policy = {}
    for part in response.headers["content-security-policy"].split(";"):
        name, _, value = part.strip().partition(" ")
        policy[name] = value
    return policy


# --- 첫 화면 ------------------------------------------------------------------


def test_front_page_is_the_upload_screen_not_the_api_docs(client):
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'type="file"' in response.text  # 파일을 고르는 입력이 있다
    assert "swagger" not in response.text.lower()


def test_api_docs_are_still_available_for_developers(client):
    assert client.get("/docs").status_code == 200


def test_every_file_the_page_refers_to_is_served(client):
    paths = asset_paths(client.get("/").text)

    assert any(path.endswith(".css") for path in paths)
    assert any(path.endswith(".js") for path in paths)
    for path in paths:
        assert client.get(path).status_code == 200, path


def test_scripts_are_served_with_a_javascript_content_type(client):
    # 브라우저는 형식이 자바스크립트가 아닌 모듈 스크립트를 실행하지 않는다.
    for name in ("app.js", "logic.mjs"):
        response = client.get(f"/static/{name}")

        assert response.status_code == 200, name
        assert "javascript" in response.headers["content-type"], name


def test_files_outside_the_static_folder_are_not_served(client):
    for path in ("/static/%2e%2e/config.py", "/static/..%2fconfig.py", "/static/nope.js"):
        assert client.get(path).status_code == 404, path


# --- 보안 헤더 ----------------------------------------------------------------


def test_page_and_its_files_carry_security_headers(client):
    for path in ("/", "/static/app.js"):
        response = client.get(path)
        policy = csp_of(response)

        assert policy["default-src"] == "'none'", path
        assert policy["script-src"] == "'self'", path
        assert policy["style-src"] == "'self'", path
        assert policy["frame-ancestors"] == "'none'", path
        assert "unsafe" not in response.headers["content-security-policy"], path
        assert response.headers["x-content-type-options"] == "nosniff", path
        assert response.headers["referrer-policy"] == "no-referrer", path


def test_page_has_nothing_inline_that_its_own_policy_would_block(client):
    """CSP가 'self'만 허용하므로, 페이지 안에 직접 쓴 스크립트·스타일이 있으면 브라우저가 막는다."""
    html = client.get("/").text

    assert not re.search(r"<script(?![^>]*\bsrc=)", html)  # src 없는 <script>
    assert "<style" not in html
    assert not re.search(r"\sstyle=", html)
    assert not re.search(r"\son[a-z]+=", html)  # onclick 같은 속성
    assert not re.search(r'(?:src|href)="https?://', html)  # 바깥 주소에서 가져오는 파일이 없다


def test_page_may_only_connect_to_itself_when_upload_flow_is_off(client):
    assert csp_of(client.get("/"))["connect-src"] == "'self'"


def test_page_may_also_connect_to_the_bucket_when_upload_flow_is_on():
    client = make(upload_flow=True)

    assert csp_of(client.get("/"))["connect-src"] == "'self' https://storage.googleapis.com"


def test_page_may_connect_to_the_local_emulator_when_configured():
    client = make(upload_flow=True, upload_origin="http://localhost:4443")

    assert csp_of(client.get("/"))["connect-src"] == "'self' http://localhost:4443"


def test_upload_origin_must_be_a_plain_origin():
    # 이 값은 응답 헤더에 그대로 들어간다. 주소 모양이 아니면 서버를 띄우지 않는다.
    for bad in ("storage.googleapis.com", "https://a.example/path", "https://a.example; script-src *", "http://a\r\nX: y"):
        with pytest.raises(ConfigError, match="STORAGE_EMULATOR_HOST"):
            Settings(secret_key=SECRET_KEY, upload_origin=bad).validate()


def test_upload_origin_follows_the_emulator_variable():
    assert Settings.from_env({}).upload_origin == "https://storage.googleapis.com"
    assert Settings.from_env({"STORAGE_EMULATOR_HOST": "http://localhost:4443/"}).upload_origin == "http://localhost:4443"


def test_api_responses_do_not_get_the_page_policy(client):
    # /docs(Swagger UI)는 바깥 CDN의 스크립트를 쓴다. 화면용 CSP가 붙으면 깨진다.
    for path in ("/health", "/docs", "/v1/site-config"):
        assert "content-security-policy" not in client.get(path).headers, path


# --- 화면용 설정 ---------------------------------------------------------------


def test_site_config_tells_the_page_the_limits(client):
    response = client.get("/v1/site-config")

    assert response.status_code == 200
    assert response.json() == {
        "upload_flow": False,
        "max_upload_bytes": 10 * 1024 * 1024,
        "max_pixels": 2048 * 2048,
        "min_side": 128,
        "content_types": ["image/png", "image/jpeg", "image/webp"],
        "job_retention_days": 7,
        "embed": "key",  # 6단계: 넣기 화면용. 자세한 확인은 tests/test_embed_site.py
        "embed_daily_limit": 10,
    }


def test_site_config_reports_when_the_upload_flow_is_on():
    client = make(upload_flow=True, max_upload_bytes=4096)

    body = client.get("/v1/site-config").json()

    assert body["upload_flow"] is True
    assert body["max_upload_bytes"] == 4096


def test_nothing_the_browser_can_fetch_contains_a_secret(client):
    paths = ["/", "/v1/site-config", "/openapi.json", *(f"/static/{path.name}" for path in STATIC_DIR.iterdir())]

    for path in paths:
        body = client.get(path).text

        assert SECRET_KEY not in body, path
        assert EMBED_KEY not in body, path


def test_site_config_counts_towards_the_read_limit():
    client = make(read_rate_limit_per_minute=2)

    statuses = [client.get("/v1/site-config").status_code for _ in range(3)]

    assert statuses == [200, 200, 429]


# --- 역할 ---------------------------------------------------------------------


def test_worker_role_serves_no_page():
    client = make(role="worker")

    assert client.get("/").status_code == 404
    assert client.get("/static/app.js").status_code == 404
    assert client.get("/v1/site-config").status_code == 404
    assert client.get("/health").status_code == 200


def test_api_role_serves_the_page():
    assert make(role="api").get("/").status_code == 200


# --- 화면과 API가 어긋나지 않는지 ------------------------------------------------


def test_page_script_only_calls_routes_that_exist():
    routes = set(make(upload_flow=True).get("/openapi.json").json()["paths"])
    script = (STATIC_DIR / "logic.mjs").read_text(encoding="utf-8")

    called = set(re.findall(r"""["'`](/v1/[a-z-]+)""", script))

    assert called == {"/v1/site-config", "/v1/uploads", "/v1/jobs", "/v1/detect"}
    for path in called - {"/v1/jobs"}:
        assert path in routes, path
    assert "/v1/jobs/{job_id}" in routes


def test_check_page_never_calls_embedding():
    # 확인 화면은 키 없이 누구나 쓴다. 삽입은 따로 둔 넣기 화면(/embed, 6단계)만 부르고, 그 화면은 키를 사용자에게서 받는다.
    for name in ("index.html", "app.js", "logic.mjs"):
        text = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert "/v1/embed" not in text, name
        assert "X-API-Key" not in text, name


def test_container_image_includes_the_page():
    # Dockerfile은 `COPY app ./app`으로 코드를 넣는다. 화면 파일이 app/ 안에 있어야 이미지에 들어간다.
    assert STATIC_DIR == REPO / "app" / "static"
    assert (STATIC_DIR / "index.html").is_file()
    ignored = (REPO / ".dockerignore").read_text(encoding="utf-8").split()
    assert "app" not in ignored and "static" not in ignored and "*.js" not in ignored


def test_container_image_includes_the_c2pa_trust_lists():
    # 5단계의 신뢰 목록도 같은 방식으로 이미지에 들어간다. 빠지면 서버가 뜨다가 죽는다.
    trust = REPO / "app" / "c2pa_trust"
    assert {path.name for path in trust.iterdir()} >= {
        "C2PA-TRUST-LIST.pem", "C2PA-TSA-TRUST-LIST.pem", "interim-anchors.pem", "interim-allowed.pem", "interim-store.cfg",
    }
    ignored = (REPO / ".dockerignore").read_text(encoding="utf-8").split()
    assert "*.pem" not in ignored and "*.cfg" not in ignored and "c2pa_trust" not in ignored
    assert "c2pa-python==" in (REPO / "requirements.txt").read_text(encoding="utf-8")


def test_page_has_a_place_for_the_c2pa_result(client):
    page = client.get("/").text
    for element in ("c2pa", "c2pa-label", "c2pa-title", "c2pa-summary", "c2pa-details", "c2pa-rows"):
        assert f'id="{element}"' in page, element
    # 결과가 오기 전에는 보이지 않는다. 옛 결과(c2pa가 없는 것)를 볼 때도 숨긴 채로 둔다.
    assert re.search(r'<section[^>]*id="c2pa"[^>]*hidden', page)


# --- 화면 안의 동작 (자바스크립트) ------------------------------------------------


def test_javascript_tests_pass():
    """화면의 동작(올리기 → 기다리기 → 결과, 오류 문구)은 node에 들어 있는 테스트 실행기로 확인한다."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node가 없어 자바스크립트 테스트를 건너뜁니다")

    done = subprocess.run([node, "--test", *sorted(str(path.relative_to(REPO)) for path in (REPO / "tests" / "js").glob("*.test.mjs"))], cwd=REPO, capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stdout + done.stderr


# --- 버킷의 CORS 설정 ----------------------------------------------------------


def test_bucket_cors_file_allows_what_the_page_sends():
    """브라우저는 버킷으로 PUT을 보내기 전에 "이 메서드와 헤더를 보내도 되느냐"고 먼저 묻는다.

    서버가 화면에 "이 헤더를 붙여 올려라"고 알려 주는 것이 버킷의 허용 목록에 모두 있어야 한다.
    하나라도 빠지면 브라우저가 업로드를 막고, 화면은 서버로 직접 보내는 길로 돌아간다.
    """
    rules = json.loads((REPO / "deploy" / "bucket-cors.json").read_text(encoding="utf-8"))
    upload = make(upload_flow=True).post("/v1/uploads", json={"content_type": "image/png"}).json()["upload"]

    assert len(rules) == 1
    rule = rules[0]
    assert upload["method"] in rule["method"]
    assert {name.lower() for name in upload["headers"]} <= {name.lower() for name in rule["responseHeader"]}
    assert rule["method"] == ["PUT"]  # 읽기(GET)는 열지 않는다. 화면은 버킷에서 아무것도 읽지 않는다
    assert all(origin.startswith("https://") and "*" not in origin for origin in rule["origin"])


def test_local_emulator_allows_the_same_upload_header():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")

    assert "-cors-headers=x-goog-content-length-range" in compose
