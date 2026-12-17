import pytest

from app.config import DEV_SECRET_KEY, Settings


def test_settings_are_read_from_environment():
    settings = Settings.from_env(
        {
            "WM_SECRET_KEY": "from-env",
            "WM_FALSE_POSITIVE_RATE": "1e-9",
            "WM_MAX_UPLOAD_BYTES": "2048",
            "WM_MAX_PIXELS": "40000",
        }
    )

    assert settings.secret_key == "from-env"
    assert settings.false_positive_rate == 1e-9
    assert settings.max_upload_bytes == 2048
    assert settings.max_pixels == 40000


def test_missing_environment_falls_back_to_development_defaults():
    settings = Settings.from_env({})

    assert settings.secret_key == DEV_SECRET_KEY
    assert settings.uses_dev_key is True
    assert settings.false_positive_rate == 1e-6
    assert settings.max_upload_bytes == 10 * 1024 * 1024
    assert settings.max_pixels == 2048 * 2048


def test_non_numeric_setting_is_reported_with_its_name():
    with pytest.raises(ValueError, match="WM_MAX_PIXELS"):
        Settings.from_env({"WM_MAX_PIXELS": "many"})


def test_upload_flow_is_off_until_a_bucket_is_configured():
    settings = Settings.from_env({})

    assert settings.upload_bucket == ""
    assert settings.upload_flow_enabled is False
    assert settings.signed_url_ttl_seconds == 600
    assert settings.jobs_collection == "jobs"
    assert settings.job_retention_days == 7


def test_upload_flow_settings_are_read_from_environment():
    settings = Settings.from_env(
        {
            "WM_UPLOAD_BUCKET": "my-bucket",
            "WM_SIGNED_URL_TTL_SECONDS": "120",
            "WM_JOBS_COLLECTION": "detect-jobs",
            "WM_JOB_RETENTION_DAYS": "3",
        }
    )

    assert settings.upload_bucket == "my-bucket"
    assert settings.upload_flow_enabled is True
    assert settings.signed_url_ttl_seconds == 120
    assert settings.jobs_collection == "detect-jobs"
    assert settings.job_retention_days == 3
