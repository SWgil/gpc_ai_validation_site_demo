"""6단계: 워터마크 넣기 화면(/embed)이 제대로 나가는지 확인한다.

    /embed는 이미지와 숫자를 받는 화면이다. 서버에 삽입용 키를 설정했을 때만 API 키 칸을 쓴다
    화면과 그 파일 어디에도 API 키가 없다. 키는 사용자가 넣고, 요청의 헤더로만 간다
    화면이 하루 상한을 알려 줄 수 있게 /v1/site-config에 그 값이 있다
    화면 응답에 확인 화면과 같은 보안 헤더가 붙고, 그 정책으로 화면이 돌 수 있다
    /v1/site-config의 embed 값이 삽입 API의 실제 동작과 맞는다
    화면이 보내는 것과 같은 요청으로 넣은 이미지가 실제로 검출된다
    워커 역할로 띄우면 화면이 없다

화면 안의 동작(보내기, 오류 문구, 키를 남기지 않는지)은 tests/js/embed.test.mjs가 확인한다.
"""
import io
import re

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import _api_key_header, create_app
from app.site import STATIC_DIR
from app.watermark import MAX_MESSAGE

from .conftest import make_photo_like
from .test_site import asset_paths, csp_of

SECRET_KEY = "embed-site-test-secret-key-do-not-leak"
EMBED_KEY = "embed-site-test-embed-key-do-not-leak"
EMBED_FILES = ("embed.html", "embed.css", "embed.js", "embed-logic.mjs")


def make(**overrides) -> TestClient:
    overrides.setdefault("embed_api_key", EMBED_KEY)
    overrides.setdefault("rate_limit_per_minute", 0)
    overrides.setdefault("daily_embed_limit", 0)  # 여러 테스트가 같은 서버에 넣어 본다. 상한은 따로 확인한다
    return TestClient(create_app(Settings(secret_key=SECRET_KEY, **overrides)))


@pytest.fixture(scope="module")
def client() -> TestClient:
    return make()


@pytest.fixture(scope="module")
def photo_png() -> bytes:
    ok, buffer = cv2.imencode(".png", make_photo_like(seed=6))
    assert ok
    return buffer.tobytes()


def source(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def send_like_the_page(client: TestClient, image: bytes, message: int, key: str | None):
    """화면(embed-logic.mjs의 embedImage)이 보내는 것과 같은 요청: 폼에 image와 message, 키는 헤더."""
    header = re.search(r"KEY_HEADER = '([^']+)'", source("embed-logic.mjs")).group(1)
    return client.post(
        "/v1/embed",
        files={"image": ("photo.png", image, "image/png")},
        data={"message": str(message)},
        headers={header: key} if key else {},
    )


# --- 화면 ---------------------------------------------------------------------


def test_embed_page_is_a_form_for_image_number_and_key(client):
    response = client.get("/embed")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'type="file"' in response.text
    assert 'id="message-input"' in response.text
    assert re.search(r'<input type="password" id="key-input"[^>]*autocomplete="off"', response.text)
    assert "swagger" not in response.text.lower()


def test_key_field_and_key_help_stay_hidden_until_the_script_shows_them(client):
    # 키를 받지 않는 서버(기본)에서 키 칸이 잠깐 보였다 사라지지 않게, 처음에는 숨겨 두고 스크립트가 필요할 때 보인다.
    page = client.get("/embed").text

    assert re.search(r'<div id="key-field"[^>]*\bhidden\b', page)
    assert len(re.findall(r'<details class="key-only"[^>]*\bhidden\b', page)) == 2
    assert re.search(r'<details class="open-only"[^>]*\bhidden\b', page)
    assert re.search(r'<p id="limit-note"[^>]*\bhidden\b', page)
    assert "off-notice" not in page  # "꺼짐" 상태는 없어졌다


def test_every_file_the_embed_page_refers_to_is_served(client):
    paths = asset_paths(client.get("/embed").text)

    assert "/static/embed.js" in paths and "/static/embed.css" in paths and "/static/app.css" in paths
    for path in paths:
        assert client.get(path).status_code == 200, path


def test_embed_scripts_are_served_as_javascript(client):
    for name in ("embed.js", "embed-logic.mjs"):
        response = client.get(f"/static/{name}")

        assert response.status_code == 200, name
        assert "javascript" in response.headers["content-type"], name


def test_modules_the_embed_scripts_import_exist():
    for name in ("embed.js", "embed-logic.mjs"):
        for imported in re.findall(r"from '\./([^']+)'", source(name)):
            assert (STATIC_DIR / imported).is_file(), f"{name} → {imported}"


def test_the_two_pages_link_to_each_other(client):
    assert 'href="/embed"' in client.get("/").text
    assert 'href="/"' in client.get("/embed").text


# --- 키가 화면에 없다 -----------------------------------------------------------


def test_nothing_the_embed_page_serves_contains_a_secret(client):
    for path in ("/embed", "/v1/site-config", *(f"/static/{name}" for name in EMBED_FILES)):
        body = client.get(path).text

        assert EMBED_KEY not in body, path
        assert SECRET_KEY not in body, path


def test_key_field_starts_empty_and_page_has_no_key_like_value(client):
    html = client.get("/embed").text
    key_input = re.search(r'<input type="password" id="key-input"[^>]*>', html).group(0)

    assert "value=" not in key_input
    # 삽입용 키는 `openssl rand -hex 32`로 만든다(README 9-5). 그런 모양의 글자가 화면 파일에 박혀 있지 않다.
    for name in EMBED_FILES:
        assert not re.search(r"\b[0-9a-f]{32,}\b", source(name)), name


def test_embed_scripts_send_the_key_only_as_the_header_the_server_reads():
    logic = source("embed-logic.mjs")

    assert re.search(r"KEY_HEADER = '([^']+)'", logic).group(1) == _api_key_header.model.name
    # 키를 주소나 폼에 싣는 코드가 없다. 폼에 넣는 것은 image와 message뿐이다.
    assert set(re.findall(r"form\.append\('([a-z]+)'", logic)) == {"image", "message"}
    assert "?" not in re.search(r"fetch\('([^']+)'", logic).group(1)


def test_embed_form_is_never_posted_as_a_plain_form(client):
    # 폼을 주소로 보내면 키가 주소나 다른 곳으로 갈 수 있다. action이 없고, 정책도 폼 전송을 막는다.
    html = client.get("/embed").text

    assert "<form" in html and " action=" not in html and " method=" not in html
    assert csp_of(client.get("/embed"))["form-action"] == "'none'"


# --- 보안 헤더 ----------------------------------------------------------------


def test_embed_page_carries_the_same_security_headers_as_the_front_page(client):
    front, page = client.get("/"), client.get("/embed")

    for name in ("content-security-policy", "x-content-type-options", "referrer-policy", "x-frame-options", "cache-control"):
        assert page.headers[name] == front.headers[name], name
    policy = csp_of(page)
    assert policy["default-src"] == "'none'"
    assert policy["script-src"] == "'self'"
    assert policy["connect-src"] == "'self'"  # 화면이 키를 실은 요청을 보낼 수 있는 곳은 이 서버뿐이다
    assert "blob:" in policy["img-src"]  # 원본과 결과의 미리 보기


def test_embed_page_has_nothing_inline_that_its_own_policy_would_block(client):
    html = client.get("/embed").text

    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert "<style" not in html
    assert not re.search(r"\sstyle=", html)
    assert not re.search(r"\son[a-z]+=", html)
    assert not re.search(r'(?:src|href)="https?://', html)


def test_embed_script_never_writes_html_from_outside_text():
    for name in ("embed.js", "embed-logic.mjs"):
        text = source(name)
        assert "innerHTML" not in text and "insertAdjacentHTML" not in text and "document.write" not in text, name


# --- 화면용 설정과 삽입 API가 어긋나지 않는지 --------------------------------------


def test_site_config_says_key_when_the_service_needs_a_key(photo_png):
    client = make()

    assert client.get("/v1/site-config").json()["embed"] == "key"
    assert send_like_the_page(client, photo_png, 1, None).status_code == 401
    assert send_like_the_page(client, photo_png, 1, "wrong-key").status_code == 401
    assert send_like_the_page(client, photo_png, 1, EMBED_KEY).status_code == 200


@pytest.mark.parametrize("on_cloud_run", [False, True])
def test_site_config_says_open_when_no_key_is_configured(photo_png, on_cloud_run):
    client = make(embed_api_key="", on_cloud_run=on_cloud_run)

    assert client.get("/v1/site-config").json()["embed"] == "open"
    assert send_like_the_page(client, photo_png, 1, None).status_code == 200


def test_site_config_tells_the_page_the_daily_embed_limit(photo_png):
    client = make(embed_api_key="", daily_embed_limit=1)

    assert client.get("/v1/site-config").json()["embed_daily_limit"] == 1
    assert send_like_the_page(client, photo_png, 1, None).status_code == 200
    refused = send_like_the_page(client, photo_png, 1, None)
    assert refused.status_code == 429
    assert isinstance(refused.json()["detail"], str)  # 화면이 그대로 보여 주는 문장

    assert make(daily_embed_limit=0).get("/v1/site-config").json()["embed_daily_limit"] == 0  # 0은 상한 없음


def test_site_config_never_contains_the_key_itself():
    body = make().get("/v1/site-config").json()

    assert body["embed"] == "key"
    assert EMBED_KEY not in str(body)


# --- 화면이 보내는 요청으로 실제로 넣어지는지 --------------------------------------


def test_image_embedded_the_way_the_page_does_is_detected(client, photo_png):
    marked = send_like_the_page(client, photo_png, 4321, EMBED_KEY)

    assert marked.status_code == 200
    assert marked.headers["content-type"] == "image/png"
    assert marked.headers["x-watermark-message"] == "4321"  # 화면이 "담긴 숫자"로 보여 주는 값
    pixels = cv2.imdecode(np.frombuffer(marked.content, np.uint8), cv2.IMREAD_COLOR)
    original = cv2.imdecode(np.frombuffer(photo_png, np.uint8), cv2.IMREAD_COLOR)
    assert pixels.shape == original.shape

    detected = client.post("/v1/detect", files={"image": ("marked.png", io.BytesIO(marked.content), "image/png")}).json()
    assert detected["detected"] is True
    assert detected["message"] == 4321


def test_page_and_server_agree_on_the_largest_number(client, photo_png):
    logic = source("embed-logic.mjs")

    assert int(re.search(r"MAX_MESSAGE = (\d+)", logic).group(1)) == MAX_MESSAGE
    assert send_like_the_page(client, photo_png, MAX_MESSAGE, EMBED_KEY).status_code == 200
    assert send_like_the_page(client, photo_png, MAX_MESSAGE + 1, EMBED_KEY).status_code == 422


def test_embed_script_only_calls_routes_that_exist(client):
    routes = set(client.get("/openapi.json").json()["paths"])
    called = set()
    for name in ("embed.js", "embed-logic.mjs"):
        called |= set(re.findall(r"""["'`](/v1/[a-z-]+)""", source(name)))

    assert called == {"/v1/embed"}  # 한도는 logic.mjs의 loadConfig로 받는다(/v1/site-config)
    assert called <= routes


def test_wrong_keys_typed_into_the_page_count_towards_the_rate_limit(photo_png):
    # 화면이 생기면 키를 이것저것 넣어 보기 쉬워진다. 틀린 키도 호출 제한에 센다(9-2).
    client = make(rate_limit_per_minute=2)

    statuses = [send_like_the_page(client, photo_png, 1, f"guess-{n}").status_code for n in range(3)]

    assert statuses == [401, 401, 429]


# --- 역할 ---------------------------------------------------------------------


def test_worker_role_serves_no_embed_page():
    client = make(role="worker")

    assert client.get("/embed").status_code == 404
    assert client.get("/static/embed.js").status_code == 404


def test_api_role_serves_the_embed_page():
    assert make(role="api").get("/embed").status_code == 200


def test_embed_page_is_not_listed_as_an_api():
    assert "/embed" not in make().get("/openapi.json").json()["paths"]
