"""3단계 인증: API 키 비교와 Pub/Sub push 토큰 검증.

토큰 검증은 테스트 안에서 만든 임시 키로 진짜 JWT를 서명해 실제 검증 코드를 돌린다.
Google의 공개 키 목록을 받아 오는 자리에만 가짜 응답을 끼운다.
"""
import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth import crypt, jwt

from app.security import REMOVED_SIGNATURE, GooglePushVerifier, PushAuthError, api_key_matches

AUDIENCE = "https://watermark-api-abc123-uc.a.run.app"
PUSH_ACCOUNT = "wm-push-invoker@test-project.iam.gserviceaccount.com"


# --- API 키 ------------------------------------------------------------------


def test_matching_api_key_is_accepted():
    assert api_key_matches("s3cret-key", "s3cret-key") is True


@pytest.mark.parametrize("provided", [None, "", "wrong", "s3cret-ke", "s3cret-key "])
def test_missing_or_wrong_api_key_is_rejected(provided):
    assert api_key_matches(provided, "s3cret-key") is False


def test_nothing_matches_when_no_key_is_configured():
    assert api_key_matches("", "") is False
    assert api_key_matches("anything", "") is False


def test_api_key_with_non_ascii_characters_is_compared_without_error():
    assert api_key_matches("열쇠", "열쇠") is True
    assert api_key_matches("열쇠", "s3cret-key") is False


# --- push 토큰 ---------------------------------------------------------------


class SigningKey:
    """Google의 서명 키 하나를 흉내 낸다: 개인 키로 토큰을 서명하고, 인증서(공개 키)를 내준다."""

    def __init__(self, key_id: str):
        self.key_id = key_id
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        self._signer = crypt.RSASigner.from_string(pem, key_id)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-issuer")])
        now = datetime.now(UTC)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        self.certificate = certificate.public_bytes(serialization.Encoding.PEM).decode()

    def token(self, **overrides) -> str:
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": AUDIENCE,
            "email": PUSH_ACCOUNT,
            "email_verified": True,
            "sub": "1234567890",
            "iat": now,
            "exp": now + 3600,
        }
        claims.update(overrides)
        return jwt.encode(self._signer, claims).decode()


class CertsEndpoint:
    """Google의 공개 키 목록 주소 흉내. 몇 번 불렸는지 센다."""

    def __init__(self, *keys: SigningKey):
        self.keys = list(keys)
        self.calls = 0
        self.status = 200

    def __call__(self, url, method="GET", **kwargs):
        self.calls += 1
        body = json.dumps({key.key_id: key.certificate for key in self.keys}).encode()
        return type("Response", (), {"status": self.status, "data": body, "headers": {}})()


class Clock:
    def __init__(self):
        self.now = 5000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(scope="module")
def google_key() -> SigningKey:
    return SigningKey("key-1")


@pytest.fixture(scope="module")
def other_key() -> SigningKey:
    return SigningKey("key-2")


@pytest.fixture
def certs(google_key) -> CertsEndpoint:
    return CertsEndpoint(google_key)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def verifier(certs, clock) -> GooglePushVerifier:
    return GooglePushVerifier(AUDIENCE, PUSH_ACCOUNT, fetch=certs, clock=clock)


def test_token_from_our_subscription_is_accepted(verifier, google_key):
    verifier.verify(f"Bearer {google_key.token()}")  # 예외가 나지 않으면 통과


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer ", "Basic dXNlcjpwdw==", "not-a-header"])
def test_request_without_a_bearer_token_is_rejected(verifier, header):
    with pytest.raises(PushAuthError):
        verifier.verify(header)


def test_garbage_token_is_rejected(verifier):
    with pytest.raises(PushAuthError):
        verifier.verify("Bearer aaa.bbb.ccc")


def test_token_signed_by_someone_else_is_rejected(verifier, google_key):
    forger = SigningKey(google_key.key_id)  # 키 ID만 같게 맞춘 다른 키

    with pytest.raises(PushAuthError):
        verifier.verify(f"Bearer {forger.token()}")


def test_token_meant_for_another_service_is_rejected(verifier, google_key):
    with pytest.raises(PushAuthError):
        verifier.verify(f"Bearer {google_key.token(aud='https://some-other-service.a.run.app')}")


def test_expired_token_is_rejected(verifier, google_key):
    long_ago = int(time.time()) - 7200

    with pytest.raises(PushAuthError):
        verifier.verify(f"Bearer {google_key.token(iat=long_ago, exp=long_ago + 3600)}")


def test_valid_google_token_from_another_account_is_rejected(verifier, google_key):
    # Google 계정이 있으면 누구나 서명과 수신자가 맞는 토큰을 만들 수 있다. 계정까지 봐야 한다.
    with pytest.raises(PushAuthError, match="서비스 계정"):
        verifier.verify(f"Bearer {google_key.token(email='someone@gmail.com')}")


def test_token_with_unverified_email_is_rejected(verifier, google_key):
    with pytest.raises(PushAuthError, match="서비스 계정"):
        verifier.verify(f"Bearer {google_key.token(email_verified=False)}")


def test_token_without_an_email_is_rejected(verifier, google_key):
    with pytest.raises(PushAuthError):
        verifier.verify(f"Bearer {google_key.token(email=None)}")


def test_token_from_another_issuer_is_rejected(verifier, google_key):
    with pytest.raises(PushAuthError, match="Google"):
        verifier.verify(f"Bearer {google_key.token(iss='https://evil.example')}")


def test_public_keys_are_fetched_once_and_reused(verifier, certs, google_key):
    for _ in range(3):
        verifier.verify(f"Bearer {google_key.token()}")

    assert certs.calls == 1


def test_public_keys_are_fetched_again_after_an_hour(verifier, certs, clock, google_key):
    verifier.verify(f"Bearer {google_key.token()}")

    clock.now += 3601
    verifier.verify(f"Bearer {google_key.token()}")

    assert certs.calls == 2


def test_token_signed_with_a_rotated_key_is_accepted_after_refetching(verifier, certs, clock, google_key, other_key):
    verifier.verify(f"Bearer {google_key.token()}")  # 키 목록에는 key-1만 있다
    certs.keys.append(other_key)  # Google이 새 키를 추가했다
    clock.now += 120

    verifier.verify(f"Bearer {other_key.token()}")

    assert certs.calls == 2


def test_unknown_key_ids_cannot_force_a_refetch_on_every_request(verifier, certs, clock, google_key, other_key):
    verifier.verify(f"Bearer {google_key.token()}")

    for _ in range(5):  # 목록에 없는 키로 서명한 토큰을 연달아 보낸다
        clock.now += 1
        with pytest.raises(PushAuthError):
            verifier.verify(f"Bearer {other_key.token()}")

    assert certs.calls == 1


def test_failure_to_fetch_public_keys_rejects_the_request(google_key, clock):
    certs = CertsEndpoint(google_key)
    certs.status = 503
    verifier = GooglePushVerifier(AUDIENCE, PUSH_ACCOUNT, fetch=certs, clock=clock)

    with pytest.raises(PushAuthError):
        verifier.verify(f"Bearer {google_key.token()}")


# --- 비공개 서비스: Cloud Run이 서명을 지우고 넘긴 토큰 ----------------------


def without_signature(token: str) -> str:
    """Cloud Run이 비공개 서비스의 컨테이너에 넘기는 모양: 서명 자리가 고정 글자로 바뀌어 있다."""
    header, payload, _ = token.split(".")
    return f"{header}.{payload}.{REMOVED_SIGNATURE}"


@pytest.fixture
def private_service_verifier(certs, clock) -> GooglePushVerifier:
    return GooglePushVerifier(AUDIENCE, PUSH_ACCOUNT, signature_mode="cloud-run", fetch=certs, clock=clock)


def test_token_with_removed_signature_is_rejected_by_default(verifier, google_key):
    # 서비스가 공개일 때는 누구나 서명 자리에 그 글자를 써넣을 수 있다.
    with pytest.raises(PushAuthError, match="WM_PUSH_SIGNATURE"):
        verifier.verify(f"Bearer {without_signature(google_key.token())}")


def test_private_service_accepts_token_whose_signature_cloud_run_removed(private_service_verifier, google_key, certs):
    private_service_verifier.verify(f"Bearer {without_signature(google_key.token())}")

    assert certs.calls == 0  # 서명을 볼 수 없으니 공개 키도 받지 않는다


@pytest.mark.parametrize(
    "overrides",
    [
        {"email": "someone@gmail.com"},
        {"email_verified": False},
        {"aud": "https://some-other-service.a.run.app"},
        {"iss": "https://evil.example"},
        {"exp": 1_000_000_000},
    ],
    ids=["other-account", "unverified-email", "other-audience", "other-issuer", "expired"],
)
def test_private_service_still_checks_who_the_token_is_for(private_service_verifier, google_key, overrides):
    with pytest.raises(PushAuthError):
        private_service_verifier.verify(f"Bearer {without_signature(google_key.token(**overrides))}")


def test_private_service_rejects_unreadable_token_with_removed_signature(private_service_verifier):
    with pytest.raises(PushAuthError):
        private_service_verifier.verify(f"Bearer aaa.bbb.{REMOVED_SIGNATURE}")


def test_private_service_still_verifies_tokens_that_keep_their_signature(private_service_verifier, google_key):
    forger = SigningKey(google_key.key_id)

    private_service_verifier.verify(f"Bearer {google_key.token()}")
    with pytest.raises(PushAuthError):
        private_service_verifier.verify(f"Bearer {forger.token()}")
