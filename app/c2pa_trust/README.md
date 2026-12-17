# C2PA 신뢰 목록

C2PA 서명을 검증할 때 "이 서명자를 믿을 수 있는가"를 정하는 인증서 목록입니다. `app/c2pa_check.py`가 읽습니다.
다른 곳에서 받아 온 파일이고, 내용은 고치지 않았습니다. 2026년 12월 17일에 받았습니다.

| 파일 | 무엇 | 받은 곳 | 인증서 수 | SHA-256 |
|---|---|---|---|---|
| `C2PA-TRUST-LIST.pem` | 공식 C2PA 신뢰 목록. 서명 인증서를 내주는 발급자 | `c2pa-org/conformance-public` 저장소의 `trust-list/` | 34 | `62673a9e68e30f953eda65b4171e980ee111e1f12385989b1230fdfe787bfae8` |
| `C2PA-TSA-TRUST-LIST.pem` | 공식 C2PA 타임스탬프 기관 목록. 서명 시각을 증명하는 기관의 발급자 | 같은 곳 | 24 | `eca8347ee71e31d226e00c85b15aca356116fefe6c26ed8c0ee1f954115b1990` |
| `interim-anchors.pem` | 임시 목록의 발급자. 2026년 1월 1일에 동결됨 | `contentauth/verify-site` 저장소의 `static/trust/anchors.pem` | 27 | `db57e50b9bd4e4c786cbb91f38fd85e2af6a9d5412438a8cddcc42688df07ae5` |
| `interim-allowed.pem` | 임시 목록에서 발급자와 상관없이 그 자체로 믿는 서명 인증서 | 같은 저장소의 `static/trust/allowed.pem` | 115 | `dfe328032e56f98b83f27f48a3642314124568b9f71ff471dffabf9b307c65d5` |
| `interim-store.cfg` | 임시 목록에서 서명 인증서가 가져야 하는 용도(EKU)의 목록 | 같은 저장소의 `static/trust/store.cfg` | - | `1044c30a906b0c9cbe28b4a4c0002ca56a718f0ae22b9af83238543a07d0e718` |

## 사용 조건

- `C2PA-TRUST-LIST.pem`, `C2PA-TSA-TRUST-LIST.pem`: © C2PA. Creative Commons Attribution 4.0 International (CC BY 4.0)
  https://github.com/c2pa-org/conformance-public
- `interim-*`: © Content Authenticity Initiative. Apache License 2.0
  https://github.com/contentauth/verify-site

## 새로 받기

공식 목록에는 새 발급자가 계속 추가됩니다. 목록이 낡으면 새 제품의 서명이 "신뢰 목록에 없음"으로 나옵니다. 임시 목록은 동결되어 바뀌지 않습니다.
새로 받는 명령은 저장소 README의 11-9에 있습니다. 받은 뒤에는 이 표의 날짜와 SHA-256을 고치고, 테스트를 돌리고, 이미지를 다시 빌드합니다.
