"""3단계: 누가 불렀는지 확인하는 부분.

    /v1/embed               X-API-Key 헤더의 값이 우리가 정한 키와 같은지 본다
    /internal/pubsub/push   Authorization 헤더의 토큰이 "우리 구독이 보낸 것"인지 본다

2단계까지는 이 확인을 Cloud Run의 IAM(`--no-allow-unauthenticated`)에만 맡겼다.
서비스를 공개하면(`allUsers`에게 `run.invoker`) 그 문이 통째로 열리므로, 앱이 직접 확인해야 한다.
"""
from __future__ import annotations

import base64
import hmac
import json
import time
from collections.abc import Callable
from typing import Any, Protocol


def api_key_matches(provided: str | None, expected: str) -> bool:
    """두 키가 같은지 본다.

    `==`로 비교하면 앞에서부터 다른 글자를 만나는 순간 끝나서, 응답 시간으로 "몇 글자까지 맞았는지"가
    새어 나갈 수 있다. `hmac.compare_digest`는 내용과 상관없이 같은 시간이 걸린다.
    """
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode(), expected.encode())


class PushAuthError(Exception):
    """push 요청이 우리 구독에서 온 것이 아니다. `reason`은 로그에만 남기고 응답에는 싣지 않는다."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class PushVerifier(Protocol):
    def verify(self, authorization: str | None) -> None:
        """Authorization 헤더를 검사한다. 통과하지 못하면 PushAuthError."""


_GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")

# 비공개 서비스에서는 Cloud Run이 토큰을 먼저 검사하고, 컨테이너에는 서명 자리를 이 글자로 바꿔서 넘긴다.
# (다른 곳에 다시 쓰이지 못하게 하려는 것. Cloud Run 문제 해결 문서의 "Identity token signature redacted by Google")
REMOVED_SIGNATURE = "SIGNATURE_REMOVED_BY_GOOGLE"

SIGNATURE_VERIFY = "verify"  # 앱이 서명을 직접 검증한다 (기본값. 서비스가 공개일 때는 반드시 이쪽)
SIGNATURE_CLOUD_RUN = "cloud-run"  # 서명이 지워져 온 토큰은 Cloud Run이 검사한 것으로 믿는다 (서비스가 비공개일 때만)
SIGNATURE_MODES = (SIGNATURE_VERIFY, SIGNATURE_CLOUD_RUN)


class GooglePushVerifier:
    """Pub/Sub push 요청에 붙어 오는 신원 토큰(OIDC ID 토큰)을 검증한다.

    구독에 `--push-auth-service-account`를 주면 Pub/Sub은 요청마다
    `Authorization: Bearer <토큰>`을 붙인다. 토큰은 Google이 서명한 JWT이고 이런 내용이 들어 있다.

        iss             발급자. Google이어야 한다
        aud             수신자. 구독의 --push-auth-token-audience 값
        email           구독에 지정한 서비스 계정
        email_verified  true
        exp             만료 시각 (발급 후 1시간)

    확인하는 순서:
    1. 서명이 Google의 공개 키로 풀리는가 (누가 지어낸 토큰이 아닌가)
    2. 만료되지 않았는가, 수신자(aud)가 우리인가 (다른 서비스에 보낸 토큰을 주워 온 것이 아닌가)
    3. 서비스 계정이 우리 구독의 것인가 (Google 계정이 있는 아무나가 만든 토큰이 아닌가)

    3번이 빠지면 안 된다. 1·2번은 Google 계정만 있으면 누구나 통과하는 토큰을 만들 수 있다
    (`gcloud auth print-identity-token --audiences=...`).

    서비스가 비공개면 1번은 Cloud Run이 이미 했고, 서명은 지워진 채로 온다. 그런 토큰은 앱이 다시
    검증할 수 없으므로 `signature_mode="cloud-run"`일 때만 받아들이고, 2·3번은 그대로 확인한다.
    서비스가 공개인데 이 모드를 켜면 서명 자리에 그 글자를 써넣은 가짜 토큰이 통과하므로 켜면 안 된다.
    """

    def __init__(
        self,
        audience: str,
        service_account: str,
        *,
        signature_mode: str = SIGNATURE_VERIFY,
        fetch: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], float] = time.time,
        certs_ttl_seconds: float = 3600.0,
    ):
        self._audience = audience
        self._service_account = service_account
        self._trusts_cloud_run = signature_mode == SIGNATURE_CLOUD_RUN
        self._now = now
        self._certs = _CachedFetch(fetch or _default_fetch(), clock, certs_ttl_seconds)

    def verify(self, authorization: str | None) -> None:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise PushAuthError("Authorization 헤더에 Bearer 토큰이 없습니다")
        claims = self._decode(token.strip())
        if claims.get("iss") not in _GOOGLE_ISSUERS:
            raise PushAuthError("Google이 발급한 토큰이 아닙니다")
        if claims.get("email") != self._service_account or claims.get("email_verified") is not True:
            raise PushAuthError("구독에 지정한 서비스 계정의 토큰이 아닙니다")

    def _decode(self, token: str) -> dict:
        if token.rpartition(".")[2] == REMOVED_SIGNATURE:
            if not self._trusts_cloud_run:
                raise PushAuthError(
                    "서명이 지워진 토큰입니다. 서비스가 비공개라 Cloud Run이 먼저 검사한 것이라면 "
                    "WM_PUSH_SIGNATURE=cloud-run으로 설정하세요"
                )
            return self._claims_checked_by_cloud_run(token)
        return self._verified_claims(token)

    def _claims_checked_by_cloud_run(self, token: str) -> dict:
        """서명 없이 내용만 읽는다. 서명과 호출 권한은 Cloud Run이 확인했다고 믿는 경로."""
        try:
            payload = token.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            expires_at = float(claims["exp"])
        except (IndexError, KeyError, TypeError, ValueError):
            raise PushAuthError("토큰을 읽을 수 없습니다") from None
        if expires_at < self._now() - _CLOCK_SKEW_SECONDS:
            raise PushAuthError("만료된 토큰입니다")
        audiences = claims.get("aud")
        if self._audience not in (audiences if isinstance(audiences, list) else [audiences]):
            raise PushAuthError("다른 수신자(aud)에게 보낸 토큰입니다")
        return claims

    def _verified_claims(self, token: str) -> dict:
        from google.auth import exceptions, jwt
        from google.oauth2 import id_token

        try:
            key_id = jwt.decode_header(token).get("kid")
            # Google은 서명 키를 주기적으로 바꾼다. 기억해 둔 목록에 없는 키로 서명된 토큰이면 목록을 새로 받는다.
            if key_id is not None and not self._certs.knows_key(key_id):
                self._certs.forget_if_older_than(_MIN_REFETCH_SECONDS)
            return id_token.verify_token(token, self._certs, audience=self._audience)
        except (ValueError, exceptions.GoogleAuthError) as error:
            raise PushAuthError(f"토큰 검증 실패: {error}") from None


# 모르는 키 ID가 왔다고 매번 목록을 새로 받으면, 엉터리 토큰을 쏟아붓는 것만으로 Google에 요청을 계속 내게 만들 수 있다.
_MIN_REFETCH_SECONDS = 60.0

# 서버 사이의 시계가 조금 어긋난 것은 봐준다.
_CLOCK_SKEW_SECONDS = 10.0


class _CachedFetch:
    """Google의 공개 키 목록을 받아 오는 요청을 잠시 기억해 둔다.

    기억하지 않으면 push 요청마다 Google로 요청이 한 번씩 더 나간다.
    """

    def __init__(self, fetch: Callable[..., Any], clock: Callable[[], float], ttl_seconds: float):
        self._fetch = fetch
        self._clock = clock
        self._ttl = ttl_seconds
        self._response: Any = None
        self._fetched_at = 0.0
        self._key_ids: frozenset[str] = frozenset()

    def _fresh(self) -> bool:
        return self._response is not None and self._clock() - self._fetched_at < self._ttl

    def knows_key(self, key_id: str) -> bool:
        """기억해 둔 목록이 없으면 어차피 새로 받으므로 True."""
        return not self._fresh() or key_id in self._key_ids

    def forget_if_older_than(self, seconds: float) -> None:
        if self._response is not None and self._clock() - self._fetched_at >= seconds:
            self._response = None

    def __call__(self, url: str, method: str = "GET", **kwargs):
        if self._fresh():
            return self._response
        response = self._fetch(url, method=method, **kwargs)
        if response.status == 200:
            self._response, self._fetched_at = response, self._clock()
            self._key_ids = _key_ids(response.data)
        return response


def _key_ids(data: bytes) -> frozenset[str]:
    """키 목록 응답에서 키 ID만 꺼낸다. `{키 ID: 인증서}` 꼴과 `{"keys": [{"kid": ...}]}` 꼴이 있다."""
    try:
        document = json.loads(data)
    except ValueError:
        return frozenset()
    if isinstance(document, dict) and isinstance(document.get("keys"), list):
        return frozenset(str(key.get("kid")) for key in document["keys"] if isinstance(key, dict))
    return frozenset(document) if isinstance(document, dict) else frozenset()


def _default_fetch():
    from google.auth.transport.requests import Request

    return Request()
