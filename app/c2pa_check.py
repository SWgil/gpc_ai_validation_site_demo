"""5단계: 이미지에 붙어 있는 C2PA 정보(콘텐츠 자격 증명)를 읽고 서명을 검증한다.

워터마크와 C2PA는 다른 것이다.

    워터마크   화소 안에 숨긴 신호. 파일 형식을 바꾸거나 메타데이터를 지워도 남는다. 우리 키로 넣은 것만 찾을 수 있다
    C2PA       파일에 덧붙인 "서명된 기록"(매니페스트). 누가 무엇으로 만들었는지 적혀 있고, 누구나 검증할 수 있다.
               대신 파일을 다시 저장하거나 화면을 캡처하면 통째로 사라진다

검증은 공개 라이브러리 c2pa-python(Rust로 쓴 공식 구현 c2pa-rs의 파이썬 바인딩)에 맡기고,
이 모듈은 그 결과를 다섯 가지 상태로 정리한다.

    none         C2PA 정보가 없다
    invalid      있지만 검증에 실패했다 (서명 뒤에 내용이 바뀜, 서명이 맞지 않음, 기록이 깨짐 등)
    valid        서명과 내용은 맞지만, 서명한 인증서가 신뢰 목록에 없다 (누구나 자기 인증서로 서명할 수 있다)
    trusted      서명과 내용이 맞고, 서명한 인증서가 신뢰 목록에 있는 발급자에게서 나왔다
    unavailable  확인하지 못했다 (기록이 파일 밖 주소에 있음, 라이브러리가 파일을 읽지 못함)

invalid, valid, trusted는 라이브러리가 C2PA 규격대로 내린 판정(validation_state)을 그대로 옮긴 것이다.

읽은 글자(만든 도구 이름 등)는 파일을 만든 쪽이 적어 넣은 것이다. 길이를 자르고 제어 문자를 빼서 내보낸다.
"""
from __future__ import annotations

import io
import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any

import c2pa

from .provenance import INVALID, NONE, TRUSTED, UNAVAILABLE, VALID

TRUST_DIR = Path(__file__).resolve().parent / "c2pa_trust"

# 신뢰 목록의 이름. 응답의 trust_list에 그대로 나간다.
LIST_C2PA = "c2pa"  # C2PA가 운영하는 공식 목록. 적합성 심사를 통과한 제품의 인증서 발급자가 올라 있다
LIST_INTERIM = "interim"  # 공식 목록 이전에 쓰이던 임시 목록. 2026년 1월 1일에 동결되어 더 늘지 않는다

_UNTRUSTED = "signingCredential.untrusted"
_UNREADABLE = "manifest.unreadable"  # 이 모듈이 붙이는 코드. 기록이 깨져서 라이브러리가 읽다가 그만둔 경우
REASON_REMOTE = "remote_manifest"  # unavailable의 이유: 기록이 파일 안이 아니라 바깥 주소에 있다
_MAX_TEXT = 200  # 파일에서 읽은 글자 하나의 최대 길이
_MAX_ITEMS = 10  # 목록(문제, 작업, 출처 유형) 하나의 최대 개수

# 이 출처 유형이 적혀 있으면 "AI가 만들었다고 적혀 있다"로 본다. (IPTC Digital Source Type)
_AI_SOURCE_TYPES = frozenset({"trainedAlgorithmicMedia", "compositeWithTrainedAlgorithmicMedia"})

METHOD = f"c2pa-python {metadata.version('c2pa-python')}"


@dataclass(frozen=True)
class TrustList:
    """서명자를 믿을지 정하는 인증서 목록 한 벌."""

    name: str
    anchors: str  # 믿는 서명 인증서 발급자(루트·중간 CA)의 인증서. PEM을 이어 붙인 글자
    allowed: str = ""  # 발급자와 상관없이 그 자체로 믿는 서명 인증서. PEM
    config: str = ""  # 서명 인증서에 더 허용할 용도(EKU)의 OID 목록. 비우면 라이브러리 기본값만
    tsa_anchors: str = ""  # 믿는 타임스탬프 기관(서명 시각을 증명해 주는 곳) 발급자의 인증서. PEM


def bundled_trust_lists() -> list[TrustList]:
    """저장소에 함께 넣어 둔 신뢰 목록을 읽는다. 출처와 받은 날짜는 app/c2pa_trust/README.md에 있다."""

    def read(name: str) -> str:
        return (TRUST_DIR / name).read_text(encoding="utf-8")

    tsa = read("C2PA-TSA-TRUST-LIST.pem")
    interim = read("interim-anchors.pem")
    return [
        TrustList(LIST_C2PA, anchors=read("C2PA-TRUST-LIST.pem"), tsa_anchors=tsa),
        TrustList(
            LIST_INTERIM,
            anchors=interim,
            allowed=read("interim-allowed.pem"),
            config=read("interim-store.cfg"),
            # 임시 목록은 서명자와 타임스탬프 기관을 한 파일에 담던 때의 것이라 두 용도에 모두 쓴다.
            tsa_anchors=tsa + "\n" + interim,
        ),
    ]


class C2paVerifier:
    """c2pa-python으로 매니페스트를 읽고 검증한다.

    신뢰 목록을 앞에서부터 하나씩 적용해 본다. 공식 목록으로 믿을 수 있으면 거기서 끝내고,
    아니면 다음 목록(임시 목록)으로 다시 검증한다. 두 목록을 한데 섞지 않는 이유는,
    어느 목록으로 믿게 됐는지를 구분해 보여 주라는 것이 임시 목록 쪽의 안내이고,
    두 목록에 모두 걸리는 서명자는 공식 목록 쪽으로 보여 주기 위해서다.
    """

    def __init__(self, trust_lists: Sequence[TrustList] = ()):
        self._passes = [(trust.name, _context(trust)) for trust in trust_lists]
        if not self._passes:
            # 신뢰 목록이 없으면 서명과 내용이 맞는지만 본다. 결과는 valid까지만 나온다.
            self._passes = [(None, _context(None))]
        # 설정 객체(Context)를 요청마다 다시 쓰므로, 여러 스레드가 동시에 들어오지 않게 한 번에 하나씩만 검증한다.
        self._lock = threading.Lock()

    def check(self, data: bytes) -> dict:
        mime = sniff_mime(data)
        if mime is None:
            return {"status": UNAVAILABLE, "method": METHOD}

        report: dict = {"status": NONE, "method": METHOD}
        with self._lock:
            for name, context in self._passes:
                report = _read(data, mime, context)
                if report["status"] == TRUSTED:
                    report["trust_list"] = name
                if report["status"] != VALID:
                    # valid(서명자를 모름)일 때만 다음 목록으로 다시 본다. 나머지는 목록을 바꿔도 달라지지 않는다.
                    break
        return report


def sniff_mime(data: bytes) -> str | None:
    """파일의 첫 바이트로 형식을 알아낸다. 클라이언트가 보낸 Content-Type은 믿지 않는다."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _context(trust: TrustList | None) -> c2pa.Context:
    verify = {
        # 매니페스트는 파일 밖(어떤 URL)에 둘 수도 있다. 기본값은 그 주소로 가서 받아 오는 것인데,
        # 그러면 올린 파일이 우리 서버에게 "이 주소로 요청을 보내라"고 시킬 수 있게 된다(SSRF). 끈다.
        "remote_manifest_fetch": False,
        # 인증서 폐기 여부를 발급자 서버에 묻는 것(OCSP)도 같은 이유로 끈다. 파일에 함께 든 OCSP 응답은 그대로 쓰인다.
        "ocsp_fetch": False,
        "verify_after_reading": True,
        "verify_trust": trust is not None,
        "verify_timestamp_trust": trust is not None,
    }
    settings: dict[str, Any] = {"verify": verify}
    if trust is not None:
        signers: dict[str, Any] = {"trust_anchors": trust.anchors, "trust_uri": trust.name, "trust_kind": "manifest"}
        if trust.allowed:
            signers["allowed_list"] = trust.allowed
        if trust.config:
            signers["trust_config"] = trust.config
        anchors = [signers]
        if trust.tsa_anchors:
            anchors.append({"trust_anchors": trust.tsa_anchors, "trust_uri": f"{trust.name}-tsa", "trust_kind": "tsa"})
        settings["trust"] = {"anchors": anchors}
    return c2pa.Context.from_dict(settings)


# 기록이 있기는 한데 깨져 있을 때 라이브러리가 내는 오류들. 이때는 "검증 실패"로 본다.
_BROKEN = (
    c2pa.C2paError.Assertion,
    c2pa.C2paError.AssertionNotFound,
    c2pa.C2paError.Decoding,
    c2pa.C2paError.Manifest,
    c2pa.C2paError.Signature,
    c2pa.C2paError.Verify,
)


def _read(data: bytes, mime: str, context: c2pa.Context) -> dict:
    """매니페스트 저장소(파일에 든 매니페스트 전부와 검증 결과)를 읽어 정리한다."""
    try:
        with c2pa.Reader(mime, io.BytesIO(data), context=context) as reader:
            return summarize(json.loads(reader.json()))
    except c2pa.C2paError.ManifestNotFound:
        return {"status": NONE, "method": METHOD}
    except _BROKEN as error:
        return {
            "status": INVALID,
            "issues": [{"code": _UNREADABLE, "explanation": _text(str(error))}],
            "method": METHOD,
        }
    except c2pa.C2paError as error:
        if str(error).startswith("Remote"):
            # 기록이 바깥 주소에 있다는 뜻이다. 위에서 받아 오기를 껐으므로 여기서 멈춘다. 주소는 내보내지 않는다.
            return {"status": UNAVAILABLE, "reason": REASON_REMOTE, "method": METHOD}
        raise


def summarize(store: dict) -> dict:
    """라이브러리가 준 매니페스트 저장소에서 화면에 필요한 것만 골라 낸다."""
    manifests = store.get("manifests") if isinstance(store.get("manifests"), dict) else {}
    active = manifests.get(store.get("active_manifest"))
    active = active if isinstance(active, dict) else {}

    results = store.get("validation_results")
    of_active = results.get("activeManifest") if isinstance(results, dict) else None
    of_active = of_active if isinstance(of_active, dict) else {}
    failures = _codes(of_active.get("failure"))
    # 이 파일이 재료로 쓴 다른 파일(ingredient)의 기록에서 나온 실패도 함께 본다.
    deltas = results.get("ingredientDeltas") if isinstance(results, dict) else None
    for delta in deltas if isinstance(deltas, list) else []:
        inner = delta.get("validationDeltas") if isinstance(delta, dict) else None
        failures += _codes(inner.get("failure")) if isinstance(inner, dict) else []
    # "서명자를 모른다"는 실패가 아니라 valid 상태로 따로 보여 주므로 문제 목록에서는 뺀다.
    issues = [item for item in failures if item["code"] != _UNTRUSTED]

    # 판정은 라이브러리가 C2PA 규격의 정의대로 내린 것을 옮긴다. 모르는 값은 안전한 쪽(실패)으로 본다.
    status = {"Trusted": TRUSTED, "Valid": VALID}.get(store.get("validation_state"), INVALID)
    if not active:
        status = INVALID

    actions, source_types = _actions(active)
    signature = active.get("signature_info") if isinstance(active.get("signature_info"), dict) else {}
    return {
        "status": status,
        "trust_list": None,
        "signer": {
            "issuer": _text(signature.get("issuer")),
            "common_name": _text(signature.get("common_name")),
            "algorithm": _text(signature.get("alg")),
            "signed_at": _text(signature.get("time")),
        },
        "claim_generator": _generator(active),
        "title": _text(active.get("title")),
        "actions": actions,
        "digital_source_types": source_types,
        "ai_generated": any(kind in _AI_SOURCE_TYPES for kind in source_types),
        "ingredient_count": len(active["ingredients"]) if isinstance(active.get("ingredients"), list) else 0,
        "manifest_count": len(manifests),
        "issues": issues[:_MAX_ITEMS],
        "method": METHOD,
    }


def _codes(items: Any) -> list[dict]:
    """검증 결과 목록에서 코드와 설명만 꺼낸다."""
    found = []
    for item in items if isinstance(items, list) else []:
        code = _text(item.get("code")) if isinstance(item, dict) else None
        if code:
            found.append({"code": code, "explanation": _text(item.get("explanation"))})
    return found


def _generator(manifest: dict) -> str | None:
    """매니페스트를 만든 도구의 이름과 버전."""
    info = manifest.get("claim_generator_info")
    first = info[0] if isinstance(info, list) and info and isinstance(info[0], dict) else {}
    name, version = _text(first.get("name")), _text(first.get("version"))
    if name:
        return _text(f"{name} {version}") if version else name
    return _text(manifest.get("claim_generator"))


def _actions(manifest: dict) -> tuple[list[str], list[str]]:
    """매니페스트의 작업 기록에서 (무엇을 했는지, 출처 유형)을 꺼낸다. 중복은 빼고 적힌 순서를 지킨다."""
    actions: list[str] = []
    source_types: list[str] = []
    assertions = manifest.get("assertions")
    for assertion in assertions if isinstance(assertions, list) else []:
        if not isinstance(assertion, dict) or not str(assertion.get("label", "")).startswith("c2pa.actions"):
            continue
        data = assertion.get("data")
        entries = data.get("actions") if isinstance(data, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            action = _text(entry.get("action"))
            if action and action not in actions:
                actions.append(action)
            # 출처 유형은 "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia" 같은 주소로 적힌다.
            # 마지막 낱말만 남긴다.
            source = _text(entry.get("digitalSourceType"))
            kind = source.rstrip("/").rsplit("/", 1)[-1] if source else None
            if kind and kind not in source_types:
                source_types.append(kind)
    return actions[:_MAX_ITEMS], source_types[:_MAX_ITEMS]


def _text(value: Any) -> str | None:
    """파일에서 읽은 값을 내보낼 글자로 다듬는다. 글자가 아니면 None, 제어 문자는 빼고, 길면 자른다."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(char for char in value if char.isprintable()).strip()
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= _MAX_TEXT else cleaned[: _MAX_TEXT - 1] + "…"
