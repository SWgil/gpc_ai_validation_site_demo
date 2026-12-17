import pytest

from app.config import DEV_SECRET_KEY, ConfigError, Settings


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


# --- 3단계 -------------------------------------------------------------------


def test_security_settings_default_to_local_development():
    settings = Settings.from_env({})

    assert settings.embed_api_key == ""
    assert settings.push_auth_configured is False
    assert settings.push_signature == "verify"
    assert settings.rate_limit_per_minute == 30
    assert settings.read_rate_limit_per_minute == 120
    assert settings.daily_upload_limit == 10
    assert settings.daily_embed_limit == 10
    assert settings.trusted_proxy_hops == 1
    assert settings.role == "all"
    assert settings.on_cloud_run is False
    assert settings.log_format == "text"


def test_security_settings_are_read_from_environment():
    settings = Settings.from_env(
        {
            "WM_SECRET_KEY": "from-secret-manager",
            "WM_EMBED_API_KEY": "embed-key",
            "WM_PUSH_SERVICE_ACCOUNT": "wm-push-invoker@p.iam.gserviceaccount.com",
            "WM_PUSH_AUDIENCE": "https://svc.a.run.app",
            "WM_RATE_LIMIT_PER_MINUTE": "10",
            "WM_READ_RATE_LIMIT_PER_MINUTE": "50",
            "WM_DAILY_UPLOAD_LIMIT": "200",
            "WM_DAILY_EMBED_LIMIT": "25",
            "WM_USAGE_COLLECTION": "usage-dev",
            "WM_TRUSTED_PROXY_HOPS": "2",
            "WM_ROLE": "worker",
            "GOOGLE_CLOUD_PROJECT": "wm-practice",
        }
    )

    assert settings.embed_api_key == "embed-key"
    assert settings.push_service_account == "wm-push-invoker@p.iam.gserviceaccount.com"
    assert settings.push_audience == "https://svc.a.run.app"
    assert settings.push_auth_configured is True
    assert settings.rate_limit_per_minute == 10
    assert settings.read_rate_limit_per_minute == 50
    assert settings.daily_upload_limit == 200
    assert settings.daily_embed_limit == 25
    assert settings.usage_collection == "usage-dev"
    assert settings.trusted_proxy_hops == 2
    assert (settings.role, settings.serves_api, settings.serves_worker) == ("worker", False, True)
    assert settings.project_id == "wm-practice"
    settings.validate()


def test_cloud_run_is_recognised_by_its_service_name_variable():
    settings = Settings.from_env({"K_SERVICE": "watermark-api", "WM_SECRET_KEY": "real-key"})

    assert settings.on_cloud_run is True
    assert settings.log_format == "json"  # Cloud Run 위에서는 JSON 로그가 기본
    settings.validate()


def test_log_format_can_be_chosen_explicitly():
    assert Settings.from_env({"K_SERVICE": "svc", "WM_LOG_FORMAT": "text"}).log_format == "text"
    assert Settings.from_env({"WM_LOG_FORMAT": "json"}).log_format == "json"


def test_development_key_is_refused_on_cloud_run():
    with pytest.raises(ConfigError, match="WM_SECRET_KEY"):
        Settings.from_env({"K_SERVICE": "watermark-api"}).validate()


@pytest.mark.parametrize(
    ("env", "name"),
    [
        ({"WM_ROLE": "everything"}, "WM_ROLE"),
        ({"WM_LOG_FORMAT": "xml"}, "WM_LOG_FORMAT"),
        ({"WM_PUSH_AUDIENCE": "https://svc.a.run.app"}, "WM_PUSH_SERVICE_ACCOUNT"),
        ({"WM_TRUSTED_PROXY_HOPS": "0"}, "WM_TRUSTED_PROXY_HOPS"),
        ({"WM_PUSH_SIGNATURE": "skip"}, "WM_PUSH_SIGNATURE"),
        ({"WM_C2PA": "yes"}, "WM_C2PA"),
    ],
)
def test_invalid_setting_is_reported_with_its_name(env, name):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env(env).validate()


def test_c2pa_check_is_on_unless_switched_off():
    assert Settings.from_env({}).c2pa_enabled is True
    assert Settings.from_env({"WM_C2PA": "on"}).c2pa_enabled is True
    assert Settings.from_env({"WM_C2PA": "off"}).c2pa_enabled is False
    assert Settings.from_env({"WM_C2PA": " OFF "}).c2pa_enabled is False
