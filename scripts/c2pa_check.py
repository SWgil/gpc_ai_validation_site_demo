#!/usr/bin/env python3
"""떠 있는 서비스에 실제 요청을 보내 5단계의 C2PA 검증이 동작하는지 확인한다.

    로컬:       python3 scripts/c2pa_check.py http://localhost:8080
    Cloud Run:  python3 scripts/c2pa_check.py https://<서비스 주소>
    파일 남기기: python3 scripts/c2pa_check.py https://<서비스 주소> --save out
                 (만든 시험 파일을 out/ 에 남긴다. 브라우저 화면에 직접 올려 볼 때 쓴다)

확인하는 것:
    1) C2PA가 없는 파일                                → c2pa.status = none
    2) 방금 만든 인증서로 서명한 파일                  → valid (서명은 맞지만 서명자가 신뢰 목록에 없다)
    3) 그 파일에서 화소 한 바이트를 바꾼 파일           → invalid (assertion.dataHash.mismatch)
    4) 기록이 바깥 주소에 있다고만 적힌 파일            → unavailable (서버가 그 주소로 받으러 가지 않는다)
    5) 저장소의 samples/sample.jpg                     → valid. 이 파일에는 만든 도구가 붙인 C2PA 기록이 원래 들어 있다

"확인됨(trusted)"은 이 스크립트로 만들 수 없다. 신뢰 목록에 있는 발급자의 인증서가 있어야 하기 때문이다.
그 경우는 실제 제품이 붙인 자격 증명이 든 파일을 화면에 올려서 본다(README 11-8).

서명한 시험 파일을 만들어야 하므로 c2pa-python과 Pillow가 필요하다(pip install -r requirements.txt로 깔린다).
서비스가 비공개(--no-allow-unauthenticated)면 TOKEN=$(gcloud auth print-identity-token)을 함께 준다.
파이썬 3.10 이상에서 돈다.
"""
from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from PIL import Image  # noqa: E402

from tests.c2pa_tools import make_signer, sign_image  # noqa: E402 - 위에서 경로를 넣은 뒤에 불러와야 한다

ARGS = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
SAVE = "--save" in sys.argv[1:]
BASE_URL = (ARGS[0] if ARGS else "http://localhost:8080").rstrip("/")
OUT_DIR = Path(ARGS[1]) if SAVE and len(ARGS) > 1 else None
TOKEN = os.environ.get("TOKEN", "")
SAMPLE = REPO / "samples" / "sample.jpg"

failures: list[str] = []


def detect(image: bytes) -> dict:
    """POST /v1/detect에 파일을 보내고 응답(JSON)을 돌려준다."""
    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="image.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode() + image + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    request = urllib.request.Request(BASE_URL + "/v1/detect", data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        return {"http_error": error.code, "body": error.read().decode(errors="replace")[:300]}


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'통과' if ok else '실패'}  {label}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(label)


def main() -> None:
    sample = SAMPLE.read_bytes()
    # 화소만 꺼내 다시 저장하면 파일에 붙어 있던 C2PA 기록이 떨어져 나간다. "C2PA가 없는 파일"은 이렇게 만든다.
    resaved = io.BytesIO()
    Image.open(io.BytesIO(sample)).convert("RGB").save(resaved, format="JPEG", quality=92)
    plain = resaved.getvalue()
    signer = make_signer("확인용 서명자")
    signed = sign_image(plain, "image/jpeg", signer, generator="c2pa_check.py", title="C2PA 확인용 파일")
    changed = bytearray(signed)
    changed[-2000] ^= 0xFF  # 파일 끝 쪽의 화소 자료 한 바이트. 기록(매니페스트)은 파일 앞쪽에 있다
    remote = sign_image(plain, "image/jpeg", signer, remote_url="https://c2pa.invalid/manifest.c2pa")

    files = {"plain.jpg": plain, "signed.jpg": signed, "changed.jpg": bytes(changed), "remote.jpg": remote}
    if OUT_DIR is not None:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (OUT_DIR / name).write_bytes(data)
        print(f"시험 파일을 {OUT_DIR}/ 에 남겼습니다: {', '.join(files)}")

    print(f"대상: {BASE_URL}")

    c2pa = detect(plain).get("c2pa") or {}
    check("C2PA가 없는 파일은 none", c2pa.get("status") == "none", json.dumps(c2pa, ensure_ascii=False))

    c2pa = detect(signed).get("c2pa") or {}
    check(
        "모르는 서명자가 서명한 파일은 valid (trusted가 아님)",
        c2pa.get("status") == "valid" and c2pa.get("trust_list") is None,
        f"status={c2pa.get('status')}",
    )
    check(
        "서명자와 도구, AI 생성 표시를 읽어 낸다",
        (c2pa.get("signer") or {}).get("issuer") == "확인용 서명자"
        and c2pa.get("claim_generator") == "c2pa_check.py 1.0"
        and c2pa.get("ai_generated") is True,
        json.dumps({key: c2pa.get(key) for key in ("signer", "claim_generator", "ai_generated")}, ensure_ascii=False),
    )

    c2pa = detect(bytes(changed)).get("c2pa") or {}
    codes = [issue.get("code") for issue in c2pa.get("issues") or []]
    check(
        "서명 뒤에 내용이 바뀐 파일은 invalid",
        c2pa.get("status") == "invalid" and "assertion.dataHash.mismatch" in codes,
        f"status={c2pa.get('status')}, issues={codes}",
    )

    c2pa = detect(remote).get("c2pa") or {}
    check(
        "기록이 바깥 주소에 있는 파일은 받으러 가지 않고 unavailable",
        c2pa.get("status") == "unavailable" and c2pa.get("reason") == "remote_manifest",
        json.dumps(c2pa, ensure_ascii=False),
    )

    c2pa = detect(sample).get("c2pa") or {}
    check(
        "저장소의 sample.jpg에 원래 들어 있는 기록을 읽고 서명을 검증한다",
        c2pa.get("status") in ("valid", "trusted") and c2pa.get("manifest_count", 0) >= 1,
        f"status={c2pa.get('status')}, 도구={c2pa.get('claim_generator')}",
    )

    if failures:
        print(f"실패 {len(failures)}건", file=sys.stderr)
        sys.exit(1)
    print("모두 통과")


if __name__ == "__main__":
    main()
