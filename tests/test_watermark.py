import cv2
import numpy as np
import pytest

from app.watermark import ImageTooSmallError, WatermarkEngine, binomial_tail

from .conftest import make_photo_like

KEY = "test-secret-key"


def test_watermarked_image_is_detected(photo):
    engine = WatermarkEngine(secret_key=KEY)

    result = engine.detect(engine.embed(photo))

    assert result.detected is True
    assert result.matched_bits == result.total_bits == 48


def test_image_without_watermark_is_not_detected(photo):
    engine = WatermarkEngine(secret_key=KEY)

    result = engine.detect(photo)

    assert result.detected is False
    assert result.message is None


def test_embedded_message_is_recovered(photo):
    engine = WatermarkEngine(secret_key=KEY)

    result = engine.detect(engine.embed(photo, message=51234))

    assert result.message == 51234


def test_watermark_made_with_another_key_is_not_detected(photo):
    marked = WatermarkEngine(secret_key="someone-else").embed(photo)

    result = WatermarkEngine(secret_key=KEY).detect(marked)

    assert result.detected is False


def test_watermark_is_hard_to_see(photo):
    marked = WatermarkEngine(secret_key=KEY).embed(photo)

    assert marked.shape == photo.shape
    assert marked.dtype == np.uint8
    assert cv2.PSNR(photo, marked) > 30  # 30dB 이상이면 눈으로 구분하기 어렵다


def test_watermark_survives_jpeg_compression(photo):
    engine = WatermarkEngine(secret_key=KEY)
    marked = engine.embed(photo, message=7)
    ok, jpeg = cv2.imencode(".jpg", marked, [cv2.IMWRITE_JPEG_QUALITY, 75])
    assert ok

    result = engine.detect(cv2.imdecode(jpeg, cv2.IMREAD_COLOR))

    assert result.detected is True


def test_many_clean_images_produce_no_false_positive():
    engine = WatermarkEngine(secret_key=KEY)

    results = [engine.detect(make_photo_like(seed=s, height=256, width=256)) for s in range(30)]

    assert not any(r.detected for r in results)


def test_too_small_image_is_rejected():
    engine = WatermarkEngine(secret_key=KEY)
    tiny = make_photo_like(seed=3, height=64, width=64)

    with pytest.raises(ImageTooSmallError):
        engine.embed(tiny)
    with pytest.raises(ImageTooSmallError):
        engine.detect(tiny)


@pytest.mark.parametrize("message", [-1, 65536])
def test_message_outside_16_bits_is_rejected(photo, message):
    with pytest.raises(ValueError):
        WatermarkEngine(secret_key=KEY).embed(photo, message=message)


def test_p_value_is_small_only_when_bits_match():
    engine = WatermarkEngine(secret_key=KEY)
    photo = make_photo_like(seed=5)

    assert engine.detect(engine.embed(photo)).p_value < 1e-12
    assert engine.detect(photo).p_value > 1e-4


def test_binomial_tail_matches_hand_computed_values():
    assert binomial_tail(48, 48) == pytest.approx(2.0**-48)
    assert binomial_tail(0, 48) == pytest.approx(1.0)
    # P(X >= 3 | n=4) = (C(4,3) + C(4,4)) / 16 = 5/16
    assert binomial_tail(3, 4) == pytest.approx(5 / 16)


def test_flat_image_is_not_detected_and_emits_no_warning(recwarn):
    engine = WatermarkEngine(secret_key=KEY)
    flat = np.full((256, 256, 3), 128, dtype=np.uint8)

    result = engine.detect(flat)

    assert result.detected is False
    assert len(recwarn) == 0
