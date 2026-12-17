#!/usr/bin/env bash
# `docker compose up -d`로 띄운 에뮬레이터 안에 버킷, 토픽, push 구독을 만든다.
# 실제 GCP에서 README 8-4의 gcloud 명령으로 만드는 것들의 로컬 판이다.
#
#   bash scripts/local_emulators.sh
#
# 여러 번 돌려도 된다(이미 있으면 "이미 있음"으로 넘어간다).
set -euo pipefail

PROJECT=wm-local
BUCKET=wm-local-uploads
TOPIC=wm-uploads
SUBSCRIPTION=wm-detect-push
GCS=http://localhost:4443
PUBSUB=http://localhost:8086
# Pub/Sub 에뮬레이터(컨테이너)가 호스트에서 도는 API 서버를 부르는 주소
PUSH_ENDPOINT="${PUSH_ENDPOINT:-http://host.docker.internal:8080/internal/pubsub/push}"

call() {  # call <설명> <curl 인자...>  : 200이면 "만듦", 409면 "이미 있음"
  local label="$1"; shift
  local status
  status=$(curl -sS -o /dev/null -w '%{http_code}' "$@")
  case "$status" in
    200) echo "만듦: ${label}" ;;
    409) echo "이미 있음: ${label}" ;;
    *) echo "실패(${status}): ${label}" >&2; exit 1 ;;
  esac
}

call "버킷 ${BUCKET}" -X POST -H 'Content-Type: application/json' \
  -d "{\"name\": \"${BUCKET}\"}" "${GCS}/storage/v1/b?project=${PROJECT}"

call "토픽 ${TOPIC}" -X PUT "${PUBSUB}/v1/projects/${PROJECT}/topics/${TOPIC}"

call "push 구독 ${SUBSCRIPTION} → ${PUSH_ENDPOINT}" -X PUT -H 'Content-Type: application/json' \
  -d "{\"topic\": \"projects/${PROJECT}/topics/${TOPIC}\", \"ackDeadlineSeconds\": 60, \"pushConfig\": {\"pushEndpoint\": \"${PUSH_ENDPOINT}\"}}" \
  "${PUBSUB}/v1/projects/${PROJECT}/subscriptions/${SUBSCRIPTION}"

cat <<VARS

API 서버를 띄울 때 쓸 환경 변수:
  export STORAGE_EMULATOR_HOST=${GCS}
  export FIRESTORE_EMULATOR_HOST=localhost:8085
  export GOOGLE_CLOUD_PROJECT=${PROJECT}
  export WM_UPLOAD_BUCKET=${BUCKET}
VARS
