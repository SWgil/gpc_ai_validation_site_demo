#!/usr/bin/env bash
# 실행 중인 서비스에 실제 요청을 보내 삽입 → 검출 흐름을 확인한다.
#
#   로컬:       bash scripts/smoke_test.sh http://localhost:8080
#   Cloud Run:  TOKEN=$(gcloud auth print-identity-token) bash scripts/smoke_test.sh https://<서비스 주소>
#
#   삽입용 키를 설정해 둔 서버:  API_KEY=<삽입용 API 키> bash scripts/smoke_test.sh https://<서비스 주소>
#
# TOKEN을 주면 Authorization 헤더에 실어 보낸다(비공개 Cloud Run 서비스 호출용).
# API_KEY를 주면 X-API-Key 헤더에 실어 보낸다(서버에 WM_EMBED_API_KEY가 설정돼 있을 때만 삽입에 필요. 6단계부터 기본은 키 없이 열려 있다).
# 한 번 돌릴 때마다 삽입의 하루 상한(WM_DAILY_EMBED_LIMIT, 기본 10건)에서 1건을 쓴다. 상한을 다 쓴 날에는 2)에서 429로 멈춘다.
set -euo pipefail

BASE_URL="${1:-http://localhost:8080}"
SAMPLE="$(dirname "$0")/../samples/sample.jpg"
OUT_DIR="$(mktemp -d)"
AUTH=()
if [ -n "${TOKEN:-}" ]; then AUTH+=(-H "Authorization: Bearer ${TOKEN}"); fi
if [ -n "${API_KEY:-}" ]; then AUTH+=(-H "X-API-Key: ${API_KEY}"); fi

echo "1) 상태 확인"
curl -fsS "${AUTH[@]}" "${BASE_URL}/health"; echo

echo "2) 워터마크 삽입 (메시지 1234)"
curl -fsS "${AUTH[@]}" -F "image=@${SAMPLE}" -F "message=1234" -o "${OUT_DIR}/marked.png" "${BASE_URL}/v1/embed"
echo "   저장: ${OUT_DIR}/marked.png"

echo "3) 삽입한 이미지 검출 (detected: true, message: 1234 가 나와야 함)"
MARKED=$(curl -fsS "${AUTH[@]}" -F "image=@${OUT_DIR}/marked.png" "${BASE_URL}/v1/detect")
echo "   ${MARKED}"

echo "4) 원본 이미지 검출 (detected: false 가 나와야 함)"
CLEAN=$(curl -fsS "${AUTH[@]}" -F "image=@${SAMPLE}" "${BASE_URL}/v1/detect")
echo "   ${CLEAN}"

echo "5) 사용자 화면 (4단계부터: 첫 주소가 API 문서가 아니라 파일을 올리는 화면이어야 함)"
PAGE=$(curl -fsS "${AUTH[@]}" "${BASE_URL}/")
if [[ "${PAGE}" == *'type="file"'* ]]; then echo "   파일 올리기 화면이 나옴"; else echo "   화면이 아님"; fi

echo "6) 워터마크 넣기 화면 (6단계부터: /embed가 이미지와 숫자를 받는 화면이어야 함)"
EMBED_PAGE=$(curl -fsS "${AUTH[@]}" "${BASE_URL}/embed" || true)
if [[ "${EMBED_PAGE}" == *'id="embed-form"'* ]]; then echo "   워터마크 넣기 화면이 나옴"; else echo "   화면이 아님"; fi

if [[ "${MARKED}" == *'"detected":true'* && "${MARKED}" == *'"message":1234'* && "${CLEAN}" == *'"detected":false'* \
      && "${PAGE}" == *'type="file"'* && "${EMBED_PAGE}" == *'id="embed-form"'* ]]; then
  echo "통과"
else
  echo "실패: 위 결과를 확인하세요" >&2
  exit 1
fi
