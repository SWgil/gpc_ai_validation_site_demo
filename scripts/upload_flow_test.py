#!/usr/bin/env python3
"""떠 있는 서비스에 실제 요청을 보내 2단계 업로드 흐름을 끝까지 확인한다.

    로컬:       python3 scripts/upload_flow_test.py http://localhost:8080
    Cloud Run:  TOKEN=$(gcloud auth print-identity-token) python3 scripts/upload_flow_test.py https://<서비스 주소>
    삽입용 키를 설정해 둔 서버:  API_KEY=<삽입용 API 키> python3 scripts/upload_flow_test.py https://<서비스 주소>

하는 일 (파이썬 기본 라이브러리만 쓴다):
    1) 워터마크를 넣은 이미지를 만들고(/v1/embed)
    2) 업로드 주소를 받아(/v1/uploads) 그 주소로 파일을 직접 올린 뒤
    3) 결과가 나올 때까지 /v1/jobs/{id}를 조회한다
    같은 일을 워터마크 없는 원본과, 이미지가 아닌 파일로도 해 본다.

TOKEN은 API 서버를 부를 때만 붙인다. signed URL로 올릴 때는 붙이지 않는다(주소 자체가 권한이다).
TOKEN은 서비스가 비공개일 때만 필요하다. API_KEY는 서버에 WM_EMBED_API_KEY가 설정돼 있을 때만 필요하다(6단계부터 기본은 키 없이 열려 있다).
한 번 돌릴 때마다 하루 상한에서 삽입 1건(WM_DAILY_EMBED_LIMIT)과 업로드 3건(WM_DAILY_UPLOAD_LIMIT)을 쓴다. 둘 다 기본 10건이다.
파이썬 3.8 이상에서 돈다.
"""
from __future__ import annotations  # 타입 표기(bytes | None)를 옛 파이썬에서도 쓸 수 있게 한다

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE_URL = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/")
TOKEN = os.environ.get("TOKEN", "")
API_KEY = os.environ.get("API_KEY", "")
SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "sample.jpg"
WAIT_SECONDS = 90


def call_api(method: str, path: str, *, body: bytes | None = None, content_type: str | None = None) -> bytes:
    request = urllib.request.Request(BASE_URL + path, data=body, method=method)
    if content_type:
        request.add_header("Content-Type", content_type)
    if TOKEN:
        request.add_header("Authorization", f"Bearer {TOKEN}")
    if API_KEY:
        request.add_header("X-API-Key", API_KEY)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        sys.exit(f"실패: {method} {path} → {error.code} {error.read().decode(errors='replace')}")


def embed(image: bytes, message: int) -> bytes:
    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="message"\r\n\r\n{message}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="in.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode() + image + f"\r\n--{boundary}--\r\n".encode()
    return call_api("POST", "/v1/embed", body=body, content_type=f"multipart/form-data; boundary={boundary}")


def upload_and_wait(data: bytes, content_type: str) -> dict:
    started = json.loads(
        call_api("POST", "/v1/uploads", body=json.dumps({"content_type": content_type}).encode(),
                 content_type="application/json")
    )
    upload = started["upload"]
    print(f"   작업 {started['job_id']}: 업로드 주소 받음 (만료 {upload['expires_at']})")

    # 받은 주소로, 받은 헤더를 그대로 붙여 올린다. 헤더가 다르면 서명이 맞지 않아 거절된다.
    put = urllib.request.Request(upload["url"], data=data, method=upload["method"], headers=upload["headers"])
    try:
        with urllib.request.urlopen(put, timeout=120) as response:
            print(f"   버킷에 올림: HTTP {response.status}, {len(data)}바이트")
    except urllib.error.HTTPError as error:
        sys.exit(f"실패: 업로드가 거절됨 → {error.code} {error.read().decode(errors='replace')[:500]}")

    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        job = json.loads(call_api("GET", started["result_url"]))
        if job["status"] != "pending":
            return job
        if time.monotonic() > deadline:
            sys.exit(f"실패: {WAIT_SECONDS}초가 지나도 결과가 없습니다. 버킷 알림과 push 구독, 서비스 로그를 확인하세요")
        time.sleep(1)


def check(label: str, ok: bool, job: dict) -> None:
    print(f"   {'통과' if ok else '실패'}: {label}")
    print(f"   {json.dumps(job, ensure_ascii=False)}")
    if not ok:
        sys.exit(1)


def main() -> None:
    original = SAMPLE.read_bytes()

    print("1) 워터마크 넣은 이미지 (메시지 1234) → done, detected: true, message: 1234 가 나와야 함")
    job = upload_and_wait(embed(original, 1234), "image/png")
    result = job["result"] or {}
    check("검출됨", job["status"] == "done" and result.get("detected") is True and result.get("message") == 1234, job)

    print("2) 원본 이미지 → done, detected: false 가 나와야 함")
    job = upload_and_wait(original, "image/jpeg")
    check("검출 안 됨", job["status"] == "done" and (job["result"] or {}).get("detected") is False, job)

    print("3) 이미지가 아닌 파일 → failed 가 나와야 함")
    job = upload_and_wait(b"this is not an image", "image/png")
    check("처리 실패로 기록됨", job["status"] == "failed" and bool(job["error"]), job)

    print("모두 통과")


if __name__ == "__main__":
    main()
