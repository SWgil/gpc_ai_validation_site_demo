import io

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app

from .conftest import make_photo_like


def encode(image_bgr: np.ndarray, ext: str = ".png") -> bytes:
    ok, buffer = cv2.imencode(ext, image_bgr)
    assert ok
    return buffer.tobytes()


def make_client(**overrides) -> TestClient:
    settings = Settings(secret_key="api-test-key", **overrides)
    return TestClient(create_app(settings))


@pytest.fixture
def client() -> TestClient:
    return make_client()


@pytest.fixture
def photo_png(photo) -> bytes:
    return encode(photo)


def test_health_check_reports_ok(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_embed_returns_png_with_same_dimensions(client, photo, photo_png):
    response = client.post("/v1/embed", files={"image": ("in.png", photo_png, "image/png")})

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    marked = Image.open(io.BytesIO(response.content))
    assert marked.format == "PNG"
    assert marked.size == (photo.shape[1], photo.shape[0])


def test_embedded_image_is_detected_with_its_message(client, photo_png):
    marked = client.post(
        "/v1/embed",
        files={"image": ("in.png", photo_png, "image/png")},
        data={"message": "4242"},
    ).content

    response = client.post("/v1/detect", files={"image": ("marked.png", marked, "image/png")})

    assert response.status_code == 200
    body = response.json()
    assert body["detected"] is True
    assert body["message"] == 4242
    assert body["matched_bits"] == body["total_bits"] == 48
    assert body["p_value"] < body["threshold"]
    assert body["image"] == {"width": 512, "height": 384}


def test_clean_image_is_reported_as_not_detected(client, photo_png):
    response = client.post("/v1/detect", files={"image": ("clean.png", photo_png, "image/png")})

    assert response.status_code == 200
    body = response.json()
    assert body["detected"] is False
    assert body["message"] is None


def test_jpeg_upload_is_accepted(client, photo):
    jpeg = encode(photo, ".jpg")

    response = client.post("/v1/embed", files={"image": ("in.jpg", jpeg, "image/jpeg")})

    assert response.status_code == 200


def test_grayscale_and_transparent_images_are_accepted(client, photo):
    gray = encode(cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY))
    rgba = encode(cv2.cvtColor(photo, cv2.COLOR_BGR2BGRA))

    for payload in (gray, rgba):
        marked = client.post("/v1/embed", files={"image": ("in.png", payload, "image/png")})
        assert marked.status_code == 200
        detected = client.post("/v1/detect", files={"image": ("m.png", marked.content, "image/png")})
        assert detected.json()["detected"] is True


@pytest.mark.parametrize("path", ["/v1/embed", "/v1/detect"])
def test_file_that_is_not_an_image_is_rejected(client, path):
    response = client.post(path, files={"image": ("notes.txt", b"hello, not an image", "text/plain")})

    assert response.status_code == 400
    assert "이미지" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/v1/embed", "/v1/detect"])
def test_too_small_image_is_rejected(client, path):
    tiny = encode(make_photo_like(seed=2, height=64, width=64))

    response = client.post(path, files={"image": ("tiny.png", tiny, "image/png")})

    assert response.status_code == 400
    assert "128" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/v1/embed", "/v1/detect"])
def test_upload_larger_than_byte_limit_is_rejected(photo_png, path):
    client = make_client(max_upload_bytes=1000)

    response = client.post(path, files={"image": ("big.png", photo_png, "image/png")})

    assert response.status_code == 413


@pytest.mark.parametrize("path", ["/v1/embed", "/v1/detect"])
def test_image_with_too_many_pixels_is_rejected(photo_png, path):
    client = make_client(max_pixels=100 * 100)

    response = client.post(path, files={"image": ("big.png", photo_png, "image/png")})

    assert response.status_code == 413


@pytest.mark.parametrize("message", ["-1", "65536", "abc"])
def test_invalid_message_is_rejected(client, photo_png, message):
    response = client.post(
        "/v1/embed",
        files={"image": ("in.png", photo_png, "image/png")},
        data={"message": message},
    )

    assert response.status_code == 422


def test_image_made_with_another_key_is_not_detected(client, photo_png):
    other_service = TestClient(create_app(Settings(secret_key="different-key")))
    marked = other_service.post("/v1/embed", files={"image": ("in.png", photo_png, "image/png")}).content

    response = client.post("/v1/detect", files={"image": ("m.png", marked, "image/png")})

    assert response.json()["detected"] is False
