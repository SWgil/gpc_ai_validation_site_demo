#!/usr/bin/env python3
"""떠 있는 서비스에 실제 요청을 보내 3단계의 잠금과 6단계의 삽입 설정이 걸려 있는지 확인한다.

    기본 확인:
        python3 scripts/security_check.py https://<서비스 주소>
    삽입용 키를 설정해 둔 서버에서 올바른 키까지 확인 (삽입의 하루 상한에서 1건을 쓴다):
        API_KEY=<삽입용 API 키> python3 scripts/security_check.py https://<서비스 주소>
    호출 제한까지 확인 (요청을 수십 번 보낸다. 끝난 뒤 1분쯤은 같은 주소에서 429가 난다):
        python3 scripts/security_check.py https://<서비스 주소> --rate-limit
    실제 Cloud Storage의 크기 제한과 덮어쓰기 차단까지 확인 (10MB 남짓을 한 번 올려 본다. 업로드의 하루 상한에서 2건을 쓴다):
        python3 scripts/security_check.py https://<서비스 주소> --storage

확인하는 것:
    1) /v1/embed가 서버 설정대로 동작하는지
       - 키 없이 열어 둔 서버(6단계부터 기본): 키 없이 들어가지고, 하루 상한이 걸려 있다
       - 삽입용 키를 설정한 서버: 키 없이, 틀린 키로 부르면 401
    2) 토큰 없이, 지어낸 토큰으로 /internal/pubsub/push를 부르면 401
    3) (--rate-limit) 한 주소에서 계속 부르면 429와 Retry-After
    4) (--storage) 한도보다 큰 파일은 버킷이 거절하고, 같은 주소로 두 번 올릴 수 없다

서비스가 비공개(--no-allow-unauthenticated)면 TOKEN=$(gcloud auth print-identity-token)을 함께 준다.
파이썬 기본 라이브러리만 쓰고, 파이썬 3.8 이상에서 돈다.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ARGS = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
FLAGS = {arg for arg in sys.argv[1:] if arg.startswith("--")}
BASE_URL = (ARGS[0] if ARGS else "http://localhost:8080").rstrip("/")
TOKEN = os.environ.get("TOKEN", "")
API_KEY = os.environ.get("API_KEY", "")
SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "sample.jpg"

failures = []


def request(method: str, url: str, *, body: bytes | None = None, headers: dict | None = None):
    """요청을 보내고 (상태 코드, 응답 헤더, 응답 본문)을 돌려준다. 4xx, 5xx도 예외 없이 돌려준다."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def api(method: str, path: str, *, body: bytes | None = None, headers: dict | None = None):
    headers = dict(headers or {})
    if TOKEN and "Authorization" not in headers:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return request(method, BASE_URL + path, body=body, headers=headers)


def multipart(image: bytes) -> tuple[bytes, dict]:
    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="in.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode() + image + f"\r\n--{boundary}--\r\n".encode()
    return body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"   {'통과' if ok else '실패'}: {label}" + (f" ({detail})" if detail else ""))
    if not ok:
        failures.append(label)


def site_config() -> dict:
    """화면이 읽는 서버 설정. 4단계 이전 서버처럼 이 주소가 없으면 빈 dict."""
    status, _, raw = api("GET", "/v1/site-config")
    if status != 200:
        return {}
    try:
        config = json.loads(raw)
    except ValueError:
        return {}
    return config if isinstance(config, dict) else {}


def check_embed() -> None:
    config = site_config()
    if config.get("embed") == "open":
        check_open_embed(config)
    else:
        # "key"이거나, embed 항목이 없는 6단계 이전 서버다. 이전 서버는 키가 없으면 삽입을 닫아 두었다.
        check_keyed_embed()


def check_open_embed(config: dict) -> None:
    print("1) 워터마크 삽입은 키 없이 열려 있다 (서버에 WM_EMBED_API_KEY를 설정하지 않은 상태)")
    # 이미지가 아닌 파일을 보낸다. 키 확인을 지나 이미지 검사에서 400이 나면 열려 있는 것이다.
    # 거절된 이미지는 하루 상한에 세지 않으므로 이 확인은 상한을 쓰지 않는다.
    body, headers = multipart(b"not an image")
    status, _, _ = api("POST", "/v1/embed", body=body, headers=headers)
    if status == 429:
        print("   건너뜀: 429가 남. 분당 호출 제한에 걸렸으니 1분쯤 뒤에 다시 돌려 보세요")
    else:
        check("키 없이 삽입 주소에 들어가짐", status == 400, f"HTTP {status}, 이미지가 아니라서 400이어야 함")

    limit = config.get("embed_daily_limit")
    has_limit = isinstance(limit, int) and limit > 0
    check("삽입에 하루 상한이 걸려 있음", has_limit,
          f"하루 {limit}건" if has_limit else "WM_DAILY_EMBED_LIMIT가 0이라 누구나 횟수 제한 없이 넣을 수 있음")
    if API_KEY:
        print("   참고: 이 서버는 키를 받지 않는다. API_KEY는 쓰지 않았다")


def check_keyed_embed() -> None:
    print("1) 워터마크 삽입은 API 키가 있어야 한다 (서버에 WM_EMBED_API_KEY를 설정한 상태)")
    body, headers = multipart(SAMPLE.read_bytes())

    status, _, _ = api("POST", "/v1/embed", body=body, headers=headers)
    if status == 503:
        check("키 없는 요청을 거절", True, "503: 6단계 이전 서버이고 WM_EMBED_API_KEY가 없어 삽입이 꺼져 있음")
        return
    check("키 없는 요청을 거절", status == 401, f"HTTP {status}, 401이어야 함")

    status, _, _ = api("POST", "/v1/embed", body=body, headers={**headers, "X-API-Key": "wrong-" + uuid.uuid4().hex})
    check("틀린 키를 거절", status == 401, f"HTTP {status}, 401이어야 함")

    if API_KEY:
        status, response_headers, _ = api("POST", "/v1/embed", body=body, headers={**headers, "X-API-Key": API_KEY})
        if status == 429:
            print("   건너뜀: 올바른 키로 불렀더니 429가 남. 삽입의 하루 상한을 다 썼거나 분당 제한에 걸림")
            return
        ok = status == 200 and response_headers.get("Content-Type") == "image/png"
        check("올바른 키는 통과", ok, f"HTTP {status}")
    else:
        print("   건너뜀: API_KEY를 주지 않아 올바른 키로는 불러 보지 않음")


def forged_token() -> str:
    """모양만 JWT인 가짜 토큰. 서명 자리에는 Cloud Run이 비공개 서비스에서 쓰는 글자를 흉내 내 넣는다."""

    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    header = part({"alg": "RS256", "kid": "forged", "typ": "JWT"})
    claims = part({"iss": "https://accounts.google.com", "aud": BASE_URL, "email": "attacker@example.com",
                   "email_verified": True, "exp": 4102444800})
    return f"{header}.{claims}.SIGNATURE_REMOVED_BY_GOOGLE"


def check_push() -> None:
    print("2) push 주소는 우리 구독의 토큰이 있어야 한다")
    body = json.dumps({"message": {"attributes": {"eventType": "OBJECT_FINALIZE", "bucketId": "no-such-bucket",
                                                  "objectId": "uploads/" + "0" * 32},
                                   "messageId": "security-check"},
                       "subscription": "security-check"}).encode()
    headers = {"Content-Type": "application/json"}

    if TOKEN:
        # 비공개 서비스: 토큰이 없으면 Cloud Run이 먼저 막는다(403). 내 계정의 토큰으로 들어가도 앱이 막아야 한다.
        status, _, _ = api("POST", "/internal/pubsub/push", body=body, headers=headers)
        check("내 계정의 토큰으로는 거절", status == 401, f"HTTP {status}, 401이어야 함")
        return

    status, _, _ = api("POST", "/internal/pubsub/push", body=body, headers=headers)
    if status == 404:
        check("토큰 없는 요청을 거절", True, "404: 이 서비스에는 push 경로가 없음 (WM_ROLE=api)")
        return
    if status == 503:
        check("토큰 없는 요청을 거절", True, "503: 서버에 push 검증 설정이 없어 닫혀 있음. 이 상태로는 검출도 돌지 않음")
        return
    check("토큰 없는 요청을 거절", status == 401, f"HTTP {status}, 401이어야 함. 204면 누구나 부를 수 있는 상태")

    status, _, _ = api("POST", "/internal/pubsub/push", body=body,
                       headers={**headers, "Authorization": f"Bearer {forged_token()}"})
    check("지어낸 토큰을 거절", status == 401, f"HTTP {status}, 401이어야 함")


def check_rate_limit() -> None:
    print("3) 한 주소에서 계속 부르면 429")
    body, headers = multipart(b"not an image")  # 이미지가 아니라 곧바로 400이 난다. 검출 계산을 돌리지 않는다
    for count in range(1, 201):
        status, response_headers, _ = api("POST", "/v1/detect", body=body, headers=headers)
        if status == 429:
            retry_after = response_headers.get("Retry-After", "")
            check(f"{count}번째 요청에서 429", retry_after.isdigit(), f"Retry-After: {retry_after}초")
            return
        if status != 400:
            check("호출 제한", False, f"{count}번째 요청이 HTTP {status}")
            return
    check("호출 제한", False, "200번을 보내도 429가 나지 않음. WM_RATE_LIMIT_PER_MINUTE가 0이거나 인스턴스가 많음")


def check_storage() -> None:
    print("4) 버킷이 한도보다 큰 파일과 덮어쓰기를 막는다 (실제 Cloud Storage에서만 의미가 있다)")
    started_body = json.dumps({"content_type": "image/png"}).encode()

    def start() -> dict:
        status, _, raw = api("POST", "/v1/uploads", body=started_body, headers={"Content-Type": "application/json"})
        if status != 201:
            sys.exit(f"실패: 업로드 주소를 받지 못함 → HTTP {status} {raw.decode(errors='replace')[:300]}")
        return json.loads(raw)["upload"]

    upload = start()
    limit = int(upload["headers"]["x-goog-content-length-range"].split(",")[1])
    status, _, _ = request(upload["method"], upload["url"], body=bytes(limit + 1), headers=upload["headers"])
    check(f"한도({limit}바이트)보다 1바이트 큰 파일을 거절", status == 400, f"HTTP {status}, 400이어야 함")

    upload = start()
    first, _, _ = request(upload["method"], upload["url"], body=b"first file", headers=upload["headers"])
    second, _, _ = request(upload["method"], upload["url"], body=b"second file", headers=upload["headers"])
    check("첫 번째 올리기는 성공", first == 200, f"HTTP {first}")
    check("같은 주소로 두 번째 올리기는 거절", second == 403, f"HTTP {second}, 403이어야 함")
    print("   참고: 올린 파일은 이미지가 아니라서 그 작업은 failed로 기록된다. 하루 상한에서 2건을 썼다")


def main() -> None:
    status, _, _ = api("GET", "/health")
    if status != 200:
        sys.exit(f"실패: {BASE_URL}/health → HTTP {status}. 주소가 맞는지, 비공개 서비스라면 TOKEN을 줬는지 확인하세요")
    check_embed()
    check_push()
    if "--rate-limit" in FLAGS:
        check_rate_limit()
    if "--storage" in FLAGS:
        check_storage()
    if failures:
        sys.exit("실패한 항목: " + ", ".join(failures))
    print("모두 통과")


if __name__ == "__main__":
    main()
