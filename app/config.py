"""환경 변수로 받는 설정.

Cloud Run은 설정을 환경 변수로 넘겨주는 것이 기본이다(`gcloud run deploy --set-env-vars`).
코드에 값을 박아 두지 않으면 같은 이미지를 개발·운영에서 그대로 쓸 수 있다.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

# 로컬에서 바로 돌려 볼 수 있게 하는 기본 키. 배포할 때는 반드시 WM_SECRET_KEY를 따로 준다.
DEV_SECRET_KEY = "dev-only-not-a-secret"

# 한 이미지를 어떤 역할로 띄울지. 서비스를 둘로 나눌 때 쓴다(README 9-8).
ROLE_ALL = "all"  # 모든 경로 (기본값)
ROLE_API = "api"  # 바깥에서 부르는 경로만: 검출, 삽입, 업로드 주소 발급, 결과 조회
ROLE_WORKER = "worker"  # Pub/Sub push를 받아 검출하는 경로만
ROLES = (ROLE_ALL, ROLE_API, ROLE_WORKER)

# 브라우저가 버킷에 파일을 직접 올릴 때 요청이 가는 곳. 실제 Cloud Storage의 signed URL은 이 주소로 시작한다.
GCS_ORIGIN = "https://storage.googleapis.com"
_ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")  # 주소의 "어디"까지만: https://호스트[:포트]


class ConfigError(ValueError):
    """설정이 잘못되어 서버를 띄우면 안 되는 상태."""


@dataclass(frozen=True)
class Settings:
    secret_key: str = DEV_SECRET_KEY
    false_positive_rate: float = 1e-6
    max_upload_bytes: int = 10 * 1024 * 1024  # 10MB
    max_pixels: int = 2048 * 2048  # 약 420만 화소. 이보다 크면 처리 시간과 메모리가 급격히 는다.

    # 2단계(업로드 흐름). 버킷 이름이 비어 있으면 업로드 흐름은 꺼져 있고 1단계 API만 동작한다.
    upload_bucket: str = ""
    signed_url_ttl_seconds: int = 600  # 업로드 주소의 유효 시간 (10분)
    jobs_collection: str = "jobs"  # 작업 문서를 두는 Firestore 컬렉션
    job_retention_days: int = 7  # 작업 문서에 적어 두는 만료 시각. Firestore TTL 정책이 이 값을 보고 지운다.

    # 3단계(보안과 운영).
    embed_api_key: str = ""  # /v1/embed를 부를 때 X-API-Key 헤더로 내야 하는 값. 비워 두면 키 없이 누구나 넣을 수 있다(6단계부터)
    push_service_account: str = ""  # push 요청의 토큰에 적혀 있어야 하는 서비스 계정 이메일
    push_audience: str = ""  # push 요청의 토큰에 적혀 있어야 하는 수신자(aud). 구독의 --push-auth-token-audience 값
    push_signature: str = "verify"  # verify: 앱이 서명을 검증. cloud-run: 비공개 서비스에서 Cloud Run이 지운 서명을 믿음
    rate_limit_per_minute: int = 30  # IP 하나가 1분에 보낼 수 있는 검출·삽입·업로드 시작 요청 수. 0이면 제한 없음
    read_rate_limit_per_minute: int = 120  # IP 하나가 1분에 보낼 수 있는 결과 조회 수. 0이면 제한 없음
    daily_upload_limit: int = 10  # 하루(UTC)에 발급하는 업로드 주소의 전체 상한. 0이면 제한 없음 (6단계에서 500 → 10)
    daily_embed_limit: int = 10  # 6단계: 하루(UTC)에 워터마크를 넣어 주는 횟수의 전체 상한. 0이면 제한 없음
    usage_collection: str = "usage"  # 하루 사용량을 세는 Firestore 컬렉션
    trusted_proxy_hops: int = 1  # X-Forwarded-For의 뒤에서 몇 번째가 진짜 클라이언트 IP인지 (Cloud Run 직접 호출은 1)
    role: str = ROLE_ALL
    on_cloud_run: bool = False  # Cloud Run 위에서 도는지. 참이면 설정이 빠졌을 때 "열어 두기" 대신 "닫아 두기"를 고른다
    log_format: str = "text"  # text(사람이 읽기 좋음) 또는 json(Cloud Logging이 필드를 알아봄)
    project_id: str = ""  # 로그를 요청 추적(trace)과 묶을 때 쓰는 프로젝트 ID

    # 4단계(사용자 화면). 화면이 요청을 보낼 수 있는 곳의 목록(CSP)에 넣는 업로드 주소.
    upload_origin: str = GCS_ORIGIN

    # 5단계(C2PA 검증). 끄면 검출 응답에 "c2pa" 자리가 나오지 않는다.
    c2pa_enabled: bool = True

    @property
    def uses_dev_key(self) -> bool:
        return self.secret_key == DEV_SECRET_KEY

    @property
    def upload_flow_enabled(self) -> bool:
        return bool(self.upload_bucket)

    @property
    def push_auth_configured(self) -> bool:
        return bool(self.push_service_account and self.push_audience)

    @property
    def serves_api(self) -> bool:
        return self.role in (ROLE_ALL, ROLE_API)

    @property
    def serves_worker(self) -> bool:
        return self.role in (ROLE_ALL, ROLE_WORKER)

    def validate(self) -> None:
        """띄우면 안 되는 설정이면 ConfigError를 낸다. 서버를 만들기 전에 한 번 부른다."""
        if self.role not in ROLES:
            raise ConfigError(f"WM_ROLE은 {', '.join(ROLES)} 중 하나여야 합니다: {self.role!r}")
        if self.log_format not in ("text", "json"):
            raise ConfigError(f"WM_LOG_FORMAT은 text 또는 json이어야 합니다: {self.log_format!r}")
        if bool(self.push_service_account) != bool(self.push_audience):
            raise ConfigError("WM_PUSH_SERVICE_ACCOUNT와 WM_PUSH_AUDIENCE는 둘 다 주거나 둘 다 비워야 합니다")
        if self.push_signature not in ("verify", "cloud-run"):
            raise ConfigError(f"WM_PUSH_SIGNATURE는 verify 또는 cloud-run이어야 합니다: {self.push_signature!r}")
        if self.trusted_proxy_hops < 1:
            raise ConfigError("WM_TRUSTED_PROXY_HOPS는 1 이상이어야 합니다")
        if not _ORIGIN.fullmatch(self.upload_origin):
            # 이 값은 응답 헤더(CSP)에 그대로 들어간다. 주소 모양이 아닌 값이 섞이면 정책이 깨지거나 느슨해진다.
            raise ConfigError(
                f"STORAGE_EMULATOR_HOST는 http://localhost:4443 같은 주소여야 합니다: {self.upload_origin!r}"
            )
        if self.on_cloud_run and self.uses_dev_key:
            # 개발용 키는 저장소에 공개돼 있다. 그 키로 띄우면 누구나 같은 워터마크를 만들 수 있다.
            raise ConfigError(
                "Cloud Run에서는 개발용 기본 키로 띄울 수 없습니다. WM_SECRET_KEY를 Secret Manager에서 넘겨 주세요"
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        defaults = cls()
        # Cloud Run은 컨테이너에 K_SERVICE(서비스 이름)를 항상 넣어 준다. 그 값이 있으면 Cloud Run 위다.
        on_cloud_run = bool(env.get("K_SERVICE"))
        return cls(
            secret_key=env.get("WM_SECRET_KEY") or defaults.secret_key,
            false_positive_rate=_number(env, "WM_FALSE_POSITIVE_RATE", float, defaults.false_positive_rate),
            max_upload_bytes=_number(env, "WM_MAX_UPLOAD_BYTES", int, defaults.max_upload_bytes),
            max_pixels=_number(env, "WM_MAX_PIXELS", int, defaults.max_pixels),
            upload_bucket=env.get("WM_UPLOAD_BUCKET") or defaults.upload_bucket,
            signed_url_ttl_seconds=_number(
                env, "WM_SIGNED_URL_TTL_SECONDS", int, defaults.signed_url_ttl_seconds
            ),
            jobs_collection=env.get("WM_JOBS_COLLECTION") or defaults.jobs_collection,
            job_retention_days=_number(env, "WM_JOB_RETENTION_DAYS", int, defaults.job_retention_days),
            embed_api_key=env.get("WM_EMBED_API_KEY") or defaults.embed_api_key,
            push_service_account=env.get("WM_PUSH_SERVICE_ACCOUNT") or defaults.push_service_account,
            push_audience=env.get("WM_PUSH_AUDIENCE") or defaults.push_audience,
            push_signature=env.get("WM_PUSH_SIGNATURE") or defaults.push_signature,
            rate_limit_per_minute=_number(env, "WM_RATE_LIMIT_PER_MINUTE", int, defaults.rate_limit_per_minute),
            read_rate_limit_per_minute=_number(
                env, "WM_READ_RATE_LIMIT_PER_MINUTE", int, defaults.read_rate_limit_per_minute
            ),
            daily_upload_limit=_number(env, "WM_DAILY_UPLOAD_LIMIT", int, defaults.daily_upload_limit),
            daily_embed_limit=_number(env, "WM_DAILY_EMBED_LIMIT", int, defaults.daily_embed_limit),
            usage_collection=env.get("WM_USAGE_COLLECTION") or defaults.usage_collection,
            trusted_proxy_hops=_number(env, "WM_TRUSTED_PROXY_HOPS", int, defaults.trusted_proxy_hops),
            role=env.get("WM_ROLE") or defaults.role,
            on_cloud_run=on_cloud_run,
            log_format=env.get("WM_LOG_FORMAT") or ("json" if on_cloud_run else "text"),
            project_id=env.get("GOOGLE_CLOUD_PROJECT") or defaults.project_id,
            # 로컬 에뮬레이터를 쓸 때는 업로드 주소가 에뮬레이터로 바뀐다(app/gcp.py의 EmulatorUploadStorage).
            upload_origin=(env.get("STORAGE_EMULATOR_HOST") or defaults.upload_origin).rstrip("/"),
            c2pa_enabled=_switch(env, "WM_C2PA", defaults.c2pa_enabled),
        )


def _switch(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = (env.get(name) or "").strip().lower()
    if raw == "":
        return default
    if raw in ("on", "off"):
        return raw == "on"
    raise ConfigError(f"{name}는 on 또는 off여야 합니다: {raw!r}")


def _number(env: Mapping[str, str], name: str, convert, default):
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        return convert(raw)
    except ValueError:
        raise ValueError(f"환경 변수 {name}의 값이 숫자가 아닙니다: {raw!r}") from None
