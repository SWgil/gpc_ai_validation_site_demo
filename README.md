# 워터마크 검출 실습

이미지에 보이지 않는 워터마크를 넣고, 올라온 이미지에 그 워터마크가 있는지 판정하는 작은 API 서버입니다.
Google Cloud 위에 단계별로 붙여 나갑니다.

- 1단계(1~7장): 검출 API를 만들어 로컬에서 돌려 보고, 컨테이너로 Cloud Run에 올립니다.
- 2단계(8장): 파일을 Cloud Storage에 직접 올리고, Pub/Sub으로 검출을 넘기고, 결과를 Firestore에 저장합니다.
- 3단계(보안과 운영), 4단계(공격 실험)는 이 위에 이어서 붙입니다.
- 텍스트 워터마크는 넣지 않았습니다. 공개 도구(MarkLLM 등)는 언어 모델을 함께 띄워야 해서 CPU 컨테이너에는 무겁습니다. GPU를 켜는 4단계에서 다루는 편이 맞습니다.

## 단계와 태그

각 단계가 끝난 커밋에 `stage-N` 태그를 답니다. 태그 목록만 보면 어디까지 진행됐는지 알 수 있습니다.

| 태그 | 단계 |
|---|---|
| `stage-1` | 검출 API |
| `stage-2` | 업로드 흐름 |
| `stage-3` | 보안과 운영 (예정) |
| `stage-4` | 공격 실험 (예정) |

```bash
git tag -n                 # 태그와 설명을 본다
git checkout stage-1       # 1단계가 끝난 시점의 코드를 본다
git diff stage-1 stage-2   # 두 단계 사이에 바뀐 것을 본다
```

## 1. 구성

```
watermark-detector/
├── app/
│   ├── watermark.py   삽입·검출·판정 (핵심 로직)
│   ├── main.py        HTTP API (FastAPI)
│   ├── config.py      환경 변수 설정
│   ├── images.py      올라온 파일 검사와 결과 형식 (1·2단계 공용)
│   ├── upload_flow.py 2단계: 업로드 주소 발급, 알림 수신과 검출, 결과 조회
│   ├── jobs.py        2단계: 작업 기록과 저장소 규칙
│   ├── storage.py     2단계: 업로드 저장소 규칙
│   └── gcp.py         2단계: Firestore와 Cloud Storage에 실제로 붙는 구현
├── tests/             자동 테스트 85개 (그중 10개는 에뮬레이터가 떠 있을 때만 돈다)
├── scripts/
│   ├── smoke_test.sh        떠 있는 서버에 실제 요청을 보내 1단계 API 확인
│   ├── upload_flow_test.py  떠 있는 서버에 실제 요청을 보내 2단계 흐름 확인
│   └── local_emulators.sh   로컬 에뮬레이터에 버킷, 토픽, 구독 만들기
├── deploy/bucket-lifecycle.json   버킷의 자동 삭제 규칙
├── docker-compose.yml      로컬 에뮬레이터 (Firestore, Pub/Sub, Cloud Storage)
├── samples/sample.jpg      시험용 이미지 (난수로 만든 그림)
├── Dockerfile
├── requirements.txt        실행용 패키지
└── requirements-dev.txt    테스트용 패키지
```

| 경로 | 하는 일 |
|---|---|
| `GET /health` | 서버가 살아 있는지 확인 |
| `POST /v1/embed` | 이미지(`image`)와 숫자(`message`, 0~65535)를 받아 워터마크가 든 PNG를 돌려줌 |
| `POST /v1/detect` | 이미지(`image`)를 받아 워터마크 유무를 JSON으로 돌려줌 |
| `GET /docs` | 브라우저에서 직접 눌러 볼 수 있는 API 문서 |
| `POST /v1/uploads` | (2단계) 작업을 만들고 파일을 올릴 주소를 돌려줌 |
| `GET /v1/jobs/{job_id}` | (2단계) 작업 상태와 검출 결과를 돌려줌 |
| `POST /internal/pubsub/push` | (2단계) Pub/Sub이 "파일이 올라왔다"는 알림을 전달하는 곳 |

## 2. 동작 원리

### 라이브러리

[blind-watermark](https://github.com/guofei9987/blind_watermark) 0.4.4 (MIT)를 씁니다.
이미지를 주파수 영역으로 바꿔(DWT → DCT → SVD) 4x4 블록마다 비트 하나를 숨기는 방식입니다.

고른 이유는 가볍기 때문입니다. numpy, OpenCV, PyWavelets만 있으면 됩니다.
처음 후보였던 invisible-watermark는 DWT 방식만 쓰더라도 import할 때 PyTorch가 반드시 필요해서 컨테이너가 크게 무거워집니다.

### 검출 판정

라이브러리는 어떤 이미지를 넣어도 항상 비트열을 돌려줍니다. 워터마크가 없으면 무작위에 가까운 비트가 나올 뿐입니다.
그래서 "있다/없다"를 가르는 기준은 이 프로젝트가 직접 정합니다.

```
넣는 64비트 = 서명 48비트 (비밀키에서 유도, 항상 같음) + 메시지 16비트 (요청마다 지정)
```

검출할 때는 꺼낸 비트열의 앞 48비트가 서명과 몇 개 맞는지 셉니다.
워터마크가 없다면 비트 하나가 우연히 맞을 확률은 1/2이므로, 48개 중 k개 이상 맞을 확률(p-value)을 이항분포로 계산할 수 있습니다.
이 값이 허용 오탐률(기본 100만분의 1)보다 작으면 `detected: true`입니다. 48개 중 41개 이상 맞아야 통과합니다.

응답 예시입니다.

```json
{"detected": true, "message": 1234, "matched_bits": 48, "total_bits": 48,
 "bit_accuracy": 1.0, "p_value": 3.55e-15, "threshold": 1e-06,
 "method": "blind-watermark 0.4.4 (DWT-DCT-SVD)", "image": {"width": 640, "height": 480}}
```

### 설정 (환경 변수)

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `WM_SECRET_KEY` | 개발용 고정 키 | 서명과 섞는 순서를 정하는 비밀키. 키가 다르면 서로의 워터마크를 검출하지 못함 |
| `WM_FALSE_POSITIVE_RATE` | `1e-6` | 허용 오탐률. 낮출수록 엄격해짐 |
| `WM_MAX_UPLOAD_BYTES` | `10485760` | 업로드 파일 크기 한도 (10MB) |
| `WM_MAX_PIXELS` | `4194304` | 화소 수 한도 (2048x2048) |

## 3. 로컬에서 실행

### 파이썬으로 바로 실행

```bash
python3 -m venv .venv                      # 이 프로젝트 전용 파이썬 환경을 만든다
source .venv/bin/activate                  # 그 환경을 켠다
pip install -r requirements-dev.txt        # 서버와 테스트에 필요한 패키지를 설치한다
pip install --no-deps blind-watermark==0.4.4   # 워터마크 라이브러리만 따로 설치한다 (이유는 requirements.txt 주석 참고)
python -m pytest                           # 테스트를 돌린다 (에뮬레이터가 필요한 10개는 건너뛴다)
uvicorn app.main:app --port 8080           # 서버를 8080 포트에 띄운다
```

다른 터미널에서 확인합니다.

```bash
bash scripts/smoke_test.sh http://localhost:8080   # 상태 확인 → 삽입 → 검출 → 원본 검출을 차례로 보낸다
```

직접 요청을 보내려면 이렇게 합니다.

```bash
curl -F "image=@samples/sample.jpg" -F "message=1234" -o marked.png http://localhost:8080/v1/embed   # 워터마크 삽입
curl -F "image=@marked.png" http://localhost:8080/v1/detect           # 검출됨이 나와야 함
curl -F "image=@samples/sample.jpg" http://localhost:8080/v1/detect   # 검출 안 됨이 나와야 함
```

브라우저에서 `http://localhost:8080/docs`를 열면 파일을 골라 눌러 볼 수 있습니다.

### 컨테이너로 실행

Cloud Run에 올라가는 것과 같은 이미지를 로컬에서 먼저 돌려 봅니다.

```bash
docker build -t watermark-api .                # Dockerfile대로 이미지를 만든다
docker run --rm -p 8080:8080 \
  --memory 1g --cpus 1 \
  -e WM_SECRET_KEY=local-test-key \
  watermark-api                                # Cloud Run과 같은 조건(메모리 1GB, CPU 1개)으로 띄운다
bash scripts/smoke_test.sh http://localhost:8080
```

## 4. Cloud Run에 배포

아래 명령은 사용 중인 Google Cloud 계정에서 직접 실행하는 실습입니다.
`gcloud` 설치가 번거로우면 Google Cloud 콘솔의 Cloud Shell을 쓰면 됩니다. `gcloud`와 `docker`가 이미 들어 있습니다.

전체 흐름은 이렇습니다.

```
내 코드 ──(gcloud builds submit)──▶ Cloud Build가 이미지 빌드 ──▶ Artifact Registry에 저장
                                                                        │
                              Cloud Run이 그 이미지를 받아 실행 ◀──(gcloud run deploy)
```

### 4-1. 로그인과 변수

```bash
gcloud auth login                       # 브라우저로 Google 계정에 로그인한다

export PROJECT_ID=wm-practice-abc123    # 프로젝트 ID. 전 세계에서 유일해야 하므로 뒤에 아무 글자나 붙인다
export REGION=asia-northeast3           # 서울 리전
export REPO=watermark                   # 이미지 저장소 이름
export SERVICE=watermark-api            # Cloud Run 서비스 이름
export IMAGE=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v1   # 이미지의 전체 주소
```

### 4-2. 프로젝트 만들기

프로젝트는 자원과 요금을 묶는 단위입니다. 실습용을 따로 만들면 끝나고 통째로 지울 수 있습니다.

```bash
gcloud projects create $PROJECT_ID          # 새 프로젝트를 만든다
gcloud config set project $PROJECT_ID       # 이후 명령이 이 프로젝트를 대상으로 하게 한다
gcloud billing accounts list                # 내 결제 계정 ID(XXXXXX-XXXXXX-XXXXXX 꼴)를 확인한다
export BILLING_ID=XXXXXX-XXXXXX-XXXXXX      # 위에서 확인한 ID를 넣는다
gcloud billing projects link $PROJECT_ID --billing-account=$BILLING_ID   # 프로젝트에 결제 계정을 연결한다
```

### 4-3. 예산 알림 먼저 걸기

자원을 만들기 전에 겁니다. 예산의 50%, 90%, 100%를 넘으면 결제 관리자에게 메일이 옵니다.

```bash
gcloud services enable billingbudgets.googleapis.com    # 예산 기능(API)을 켠다
gcloud billing budgets create \
  --billing-account=$BILLING_ID \
  --display-name="watermark-practice" \
  --budget-amount=10000KRW \
  --filter-projects=projects/$PROJECT_ID \
  --threshold-rule=percent=0.5 \
  --threshold-rule=percent=0.9 \
  --threshold-rule=percent=1.0                          # 이 프로젝트에 월 1만 원 예산과 알림 세 개를 건다
```

- 금액 뒤의 통화(`KRW`)는 결제 계정의 통화와 같아야 합니다. 달러 계정이면 `10USD`처럼 적습니다. 다르면 명령이 실패하므로 잘못 걸릴 일은 없습니다.
- 예산 알림은 알려 주기만 합니다. 지출을 자동으로 막지는 않습니다. 실제 상한은 아래 배포 옵션의 `--max-instances`가 담당합니다.
- 콘솔에서는 결제 > 예산 및 알림 메뉴에서 같은 설정을 할 수 있습니다.

### 4-4. 필요한 API 켜기

Google Cloud는 서비스마다 API를 켜야 쓸 수 있습니다.

```bash
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com          # Cloud Run, Artifact Registry, Cloud Build를 켠다
```

### 4-5. 이미지 저장소 만들기

```bash
gcloud artifacts repositories create $REPO \
  --repository-format=docker \
  --location=$REGION                 # 서울 리전에 Docker 이미지 저장소를 만든다
```

### 4-6. 이미지 빌드

```bash
gcloud builds submit --tag=$IMAGE .  # 현재 폴더를 Cloud Build로 올려 Dockerfile대로 빌드하고 저장소에 넣는다
```

내 컴퓨터가 아니라 Google 쪽에서 빌드되므로 로컬에 Docker가 없어도 됩니다.
권한 오류가 나면 오류 문구에 부족한 역할 이름이 나옵니다. 새 프로젝트에서는 Cloud Build가 쓰는 서비스 계정에 역할이 빠져 있을 수 있습니다.

### 4-7. 배포

```bash
export WM_SECRET_KEY=$(openssl rand -hex 32)   # 무작위 비밀키를 만든다. 따로 적어 둔다

gcloud run deploy $SERVICE \
  --image=$IMAGE \
  --region=$REGION \
  --no-allow-unauthenticated \
  --memory=1Gi \
  --cpu=1 \
  --concurrency=1 \
  --max-instances=2 \
  --timeout=60 \
  --set-env-vars=WM_SECRET_KEY=$WM_SECRET_KEY
```

| 옵션 | 뜻 |
|---|---|
| `--image` | 방금 빌드한 이미지를 실행한다 |
| `--region` | 서울 리전에 띄운다 |
| `--no-allow-unauthenticated` | 로그인한 사용자만 호출할 수 있게 한다. 주소가 알려져도 남이 요금을 쓰게 할 수 없다 |
| `--memory=1Gi` | 인스턴스당 메모리 1GB. 2048x2048 이미지 한 장을 처리하는 데 약 600MB가 든다 |
| `--cpu=1` | 인스턴스당 CPU 1개 |
| `--concurrency=1` | 인스턴스 하나가 요청을 한 번에 하나만 받는다. 아래 설명 참고 |
| `--max-instances=2` | 인스턴스를 최대 2개까지만 늘린다. 요금의 실제 상한 |
| `--timeout=60` | 요청 하나가 60초를 넘으면 끊는다 |
| `--set-env-vars` | 비밀키를 환경 변수로 넘긴다 |

`--concurrency=1`인 이유가 있습니다. 메모리 1GB, CPU 1개 컨테이너에 2048x2048 이미지 삽입 요청 3개를 동시에 보냈더니 메모리 부족으로 컨테이너가 죽었습니다.
워터마크 계산은 CPU만 쓰는 작업이라 한 인스턴스에서 여러 개를 동시에 돌려도 빨라지지 않습니다. 요청이 몰리면 인스턴스 수를 늘려 받는 것이 Cloud Run다운 방식입니다.

비밀키를 환경 변수로 넘기는 것은 1단계의 임시 방편입니다. 서비스 설정을 볼 수 있는 사람은 값을 볼 수 있습니다. 3단계에서 Secret Manager로 옮깁니다.
키를 바꾸면 이전 키로 넣은 워터마크는 더 이상 검출되지 않습니다.

### 4-8. 호출해 보기

```bash
export URL=$(gcloud run services describe $SERVICE --region=$REGION --format='value(status.url)')   # 서비스 주소를 가져온다
TOKEN=$(gcloud auth print-identity-token) bash scripts/smoke_test.sh $URL    # 내 계정의 신원 토큰을 실어 요청을 보낸다
```

브라우저에서 `/docs`를 보려면 인증을 대신 붙여 주는 프록시를 씁니다.

```bash
gcloud run services proxy $SERVICE --region=$REGION --port=8080   # localhost:8080으로 온 요청에 인증을 붙여 서비스로 넘긴다
```

이 상태에서 `http://localhost:8080/docs`를 엽니다.

### 4-9. 로그 보기

```bash
gcloud run services logs read $SERVICE --region=$REGION --limit=20   # 최근 로그 20줄을 본다
```

### 4-10. 정리

```bash
gcloud run services delete $SERVICE --region=$REGION              # 서비스를 지운다
gcloud artifacts repositories delete $REPO --location=$REGION     # 이미지 저장소를 지운다
gcloud projects delete $PROJECT_ID                                # 또는 프로젝트를 통째로 지운다
```

### 요금

- Cloud Run은 요청을 처리하는 동안만 요금이 붙습니다. 요청이 없으면 인스턴스가 0개로 줄어듭니다.
- Cloud Run 가격 페이지 기준 매월 무료 한도는 CPU 18만 vCPU초, 메모리 36만 GiB초, 요청 200만 건입니다. 실습 수준이면 이 안에 들어옵니다. (2026년 10월 27일에 저장된 페이지 사본으로 확인)
- Artifact Registry 저장 용량과 Cloud Build 빌드 시간은 Cloud Run 요금과 별개이고 각자 무료 한도가 있습니다. 이미지를 계속 쌓아 두면 저장 요금이 생길 수 있으니 실습이 끝나면 지웁니다.

## 5. 확인한 것과 못 한 것

2026년 12월 16일, 리눅스 컨테이너(파이썬 3.13, CPU 4개)에서 확인했습니다.

**직접 돌려 확인한 것**

- 자동 테스트 34개 통과. 삽입 후 검출, 메시지 복원, 워터마크 없는 이미지와 다른 키의 이미지는 검출 안 됨, JPEG 품질 75 압축 후 검출, 잘못된 입력 거절.
- `docker build`로 이미지를 만들고, 메모리 1GB와 CPU 1개 제한으로 띄워 `smoke_test.sh` 통과. 일반 사용자 권한으로 실행되고 `PORT` 값을 따르는 것도 확인.
- 워터마크 없는 이미지 600장(사진 4장의 무작위 조각 400개, 난수 그림 200개, 키 8개)에서 오탐 0건. 일치 비트 수는 평균 24.0, 표준편차 3.45로 이론값(24, 3.46)과 맞았고 최댓값은 35였습니다.
- 처리 시간(컨테이너, CPU 1개): 1024x1024 삽입 1.5초와 검출 1.0초, 2048x2048 삽입 6.0초와 검출 4.2초.
- 사진 4장에 대한 간이 내구성 시험:

| 변형 | 결과 |
|---|---|
| JPEG 품질 90, 50 | 4장 모두 검출 |
| JPEG 품질 30 | 4장 중 3장 검출 |
| 3x3 블러, 노이즈, 밝기 +20 | 4장 모두 검출 |
| 절반으로 줄였다가 원래 크기로 복원 | 4장 모두 검출 |
| 크기를 75%로 줄임 | 모두 검출 실패 |
| 왼쪽·위쪽을 10~16px 잘라냄 | 모두 검출 실패 |
| 2도 회전 | 모두 검출 실패 |

**못 한 것**

- 실제 GCP 배포. 4장의 `gcloud` 명령은 실행해 보지 못했습니다. 명령과 옵션 이름은 gcloud 570.0.0의 도움말과 대조했습니다.
- Cloud Run의 실제 처리 시간과 콜드 스타트 시간.
- 이미지 빌드는 이 환경의 네트워크 사정으로 기본 이미지에 프록시 인증서를 추가한 상태에서 했습니다. Dockerfile 자체는 그대로입니다.

## 6. 알려진 한계

4단계 공격 실험의 출발점이 됩니다.

- 크기 변경, 잘라내기, 회전에 약합니다. 블록 위치가 어긋나면 비트를 읽지 못합니다.
- 서명 48비트가 모든 이미지에 똑같이 들어갑니다. 워터마크가 든 이미지를 여러 장 모으면 공통 신호를 추정해 지우거나 다른 이미지에 옮겨 심는 공격을 생각할 수 있습니다.
- 메시지 16비트에는 오류 정정이 없습니다. 서명이 41~47개만 맞은 경우 메시지에도 틀린 비트가 있을 수 있습니다.
- 거의 흰색으로 포화된 이미지에는 삽입이 잘 안 됩니다. 값이 255에서 잘리기 때문입니다.
- 투명도(알파 채널)는 버리고 RGB로 처리합니다.
- 2048x2048보다 큰 이미지는 받지 않습니다. 4096x4096은 삽입에 약 24초와 메모리 1.9GB가 들었습니다.

## 7. 참고

- Cloud Run은 `z`로 끝나는 경로 일부를 예약해 두고 있어 상태 확인 경로를 `/healthz` 대신 `/health`로 했습니다. (Cloud Run 문서의 Known issues)
  https://docs.cloud.google.com/run/docs/known-issues
- Cloud Run 가격
  https://cloud.google.com/run/pricing

## 8. 2단계: 업로드 흐름

1단계의 `/v1/detect`는 파일을 요청에 실어 보내고 결과가 나올 때까지 연결을 붙잡고 기다립니다.
2단계는 이 둘을 떼어 놓습니다. 파일은 Cloud Storage에 직접 올리고, 검출은 따로 돌고, 결과는 나중에 조회합니다.
1단계 API는 그대로 남아 있습니다.

### 8-1. 흐름

```
클라이언트                    Cloud Run (API)              Cloud Storage         Pub/Sub            Firestore
    │ ① POST /v1/uploads ────────▶│
    │                             │── 작업 문서 생성 (pending) ───────────────────────────────────────▶│
    │◀── 작업 ID + signed URL ─────│
    │ ② PUT (파일) ───────────────────────────────────────▶│
    │                                                      │ ③ "파일이 올라왔다" 알림 ─▶│
    │                             │◀── ④ push: POST /internal/pubsub/push ────────────│
    │                             │── 파일 내려받기 ────────▶│
    │                             │── 검출 후 결과 기록 (done / failed) ──────────────────────────────▶│
    │ ⑤ GET /v1/jobs/{id} ───────▶│── 읽기 ──────────────────────────────────────────────────────────▶│
    │◀── 상태와 결과 ──────────────│
```

| 단계 | 누가 | 하는 일 |
|---|---|---|
| ① | API | 무작위 작업 ID를 만들어 Firestore에 `pending`으로 적고, `uploads/<작업 ID>` 한 곳에만 올릴 수 있는 주소(signed URL)를 만들어 준다 |
| ② | 클라이언트 | 받은 주소로 파일을 PUT 한다. API 서버를 거치지 않는다 |
| ③ | Cloud Storage | 버킷에 걸어 둔 알림이 Pub/Sub 토픽에 메시지를 낸다. 앱 코드가 발행하지 않는다 |
| ④ | Pub/Sub → API | push 구독이 메시지를 HTTP 요청으로 전달한다. API가 파일을 내려받아 검출하고 결과를 적는다 |
| ⑤ | 클라이언트 | 작업 ID로 결과를 조회한다 |

설계에서 고른 것들입니다.

- **발행을 클라이언트나 앱이 아니라 버킷 알림에 맡겼습니다.** "다 올렸다"는 클라이언트의 말을 믿을 필요가 없고, 앱에는 Pub/Sub 발행 권한도 라이브러리도 필요 없습니다.
- **pull이 아니라 push 구독입니다.** Cloud Run은 요청이 없으면 인스턴스가 0개로 줄어듭니다. 메시지를 가져가려고 계속 떠 있는 워커 대신, 메시지가 올 때만 깨어나는 쪽이 맞습니다.
- **검출은 push 요청 안에서 끝냅니다.** Cloud Run은 요청을 처리하는 동안에만 CPU를 주기 때문에, 응답부터 보내고 뒤에서 계산하면 멈출 수 있습니다.
- **응답 코드가 곧 ack입니다.** 2xx면 Pub/Sub이 다시 보내지 않고, 그 외에는 간격을 늘려 다시 보냅니다. 그래서 다시 받아도 결과가 같은 일(이미지가 아님, 관계없는 알림)은 204로 끝내고 작업에 `failed`를 적습니다. 저장소나 DB의 일시 장애는 500으로 두어 재시도를 받습니다.
- **같은 알림이 두 번 와도 한 번만 처리합니다.** Pub/Sub은 "적어도 한 번" 전달합니다. 작업이 `pending`일 때만 처리하고, 결과 기록은 Firestore 트랜잭션으로 "pending이면 쓴다"를 묶었습니다.
- **크기 제한을 주소에 넣었습니다.** signed URL은 "어디에"만 정하고 "얼마나 큰 것을"은 정하지 않습니다. `x-goog-content-length-range` 헤더를 서명에 포함해 Cloud Storage가 한도를 넘는 업로드를 받지 않게 했고, 워커가 내려받기 전에 크기를 한 번 더 확인합니다.
- **키 파일 없이 서명합니다.** Cloud Run의 자격 증명에는 개인 키가 없어서, IAM의 signBlob API에 서명을 부탁합니다. 서비스 계정에 "자기 자신의 이름으로 서명할 권한"을 주는 이유입니다(8-4의 ④).

### 8-2. API

업로드 시작입니다.

```bash
curl -X POST -H "Content-Type: application/json" -d '{"content_type": "image/png"}' http://localhost:8080/v1/uploads
```

```json
{"job_id": "06c7f53d0c4d4dc9a67f81706e0c49e0", "status": "pending",
 "upload": {"method": "PUT", "url": "https://storage.googleapis.com/<버킷>/uploads/06c7...?X-Goog-Algorithm=...",
            "headers": {"Content-Type": "image/png", "x-goog-content-length-range": "0,10485760"},
            "expires_at": "2026-12-16T09:29:49+00:00"},
 "result_url": "/v1/jobs/06c7f53d0c4d4dc9a67f81706e0c49e0"}
```

받은 주소로, 받은 헤더를 그대로 붙여 올립니다. 헤더가 하나라도 다르면 서명이 맞지 않아 거절됩니다.
이 요청에는 로그인 토큰을 붙이지 않습니다. 주소 자체가 10분짜리 권한입니다.

```bash
curl -X PUT -H "Content-Type: image/png" -H "x-goog-content-length-range: 0,10485760" --data-binary @marked.png "<upload.url>"
```

결과 조회입니다. `status`는 `pending`(아직), `done`(검출 끝), `failed`(파일을 처리할 수 없음) 중 하나입니다.
`done`의 `result`는 1단계 `/v1/detect` 응답과 같은 모양입니다.

```bash
curl http://localhost:8080/v1/jobs/06c7f53d0c4d4dc9a67f81706e0c49e0
```

```json
{"job_id": "06c7...", "status": "done", "created_at": "...", "updated_at": "...",
 "result": {"detected": true, "message": 1234, "matched_bits": 48, "total_bits": 48, "...": "..."}, "error": null}
```

추가된 설정입니다.

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `WM_UPLOAD_BUCKET` | 없음 | 업로드를 받을 버킷 이름. 비어 있으면 업로드 흐름이 꺼지고 위 세 경로는 503을 돌려준다 |
| `WM_SIGNED_URL_TTL_SECONDS` | `600` | 업로드 주소의 유효 시간 (10분) |
| `WM_JOBS_COLLECTION` | `jobs` | 작업 문서를 두는 Firestore 컬렉션 |
| `WM_JOB_RETENTION_DAYS` | `7` | 작업 문서에 적는 만료 시각. Firestore TTL 정책이 이 값을 보고 지운다 |

### 8-3. 로컬에서 에뮬레이터로 돌려 보기

Google Cloud 계정 없이 전체 흐름을 돌려 볼 수 있습니다. Docker가 필요합니다.

```bash
docker compose up -d                 # Firestore, Pub/Sub, Cloud Storage 에뮬레이터를 띄운다 (첫 실행은 이미지 약 1.8GB를 받는다)
bash scripts/local_emulators.sh      # 에뮬레이터 안에 버킷, 토픽, push 구독을 만든다

export STORAGE_EMULATOR_HOST=http://localhost:4443   # Cloud Storage 클라이언트가 에뮬레이터로 가게 한다
export FIRESTORE_EMULATOR_HOST=localhost:8085        # Firestore 클라이언트가 에뮬레이터로 가게 한다
export GOOGLE_CLOUD_PROJECT=wm-local                 # 에뮬레이터에서 쓰는 가짜 프로젝트 ID
export WM_UPLOAD_BUCKET=wm-local-uploads             # 업로드 흐름을 켠다
uvicorn app.main:app --host 0.0.0.0 --port 8080      # 서버를 띄운다
```

`--host 0.0.0.0`이 필요합니다. push 요청이 Pub/Sub 에뮬레이터 컨테이너에서 들어오기 때문에, 내 컴퓨터 안에서만 듣는 기본값으로는 닿지 않습니다.

다른 터미널에서 확인합니다.

```bash
python3 scripts/upload_flow_test.py http://localhost:8080   # 워터마크 있는 이미지, 원본, 이미지 아닌 파일을 차례로 올려 결과를 본다
python -m pytest                                            # 위 환경 변수가 있으면 건너뛰던 10개까지 85개가 모두 돈다
docker compose down                                         # 에뮬레이터를 내린다 (데이터도 사라진다)
```

에뮬레이터가 확인해 주지 않는 것이 있습니다. 권한(IAM), signed URL의 서명과 크기 제한, push 요청의 인증은 검사하지 않습니다.
에뮬레이터 모드의 업로드 주소는 서명이 없는 가짜 주소입니다. 이 부분은 실제 GCP에서만 확인됩니다.

### 8-4. GCP에 리소스 만들기

4장까지 마쳐서 Cloud Run 서비스가 떠 있고, 4-1의 변수(`PROJECT_ID`, `REGION`, `REPO`, `SERVICE`)가 설정된 상태에서 시작합니다.
아래 명령도 사용 중인 Google Cloud 계정에서 직접 실행하는 실습입니다. 순서대로 실행합니다.

#### ⓪ 변수

```bash
export BUCKET=$PROJECT_ID-uploads                                    # 버킷 이름. 전 세계에서 유일해야 해서 프로젝트 ID를 붙인다
export TOPIC=wm-uploads                                              # "파일이 올라왔다" 알림이 들어오는 토픽
export DEAD_TOPIC=wm-uploads-dead                                    # 계속 실패한 알림을 옮겨 두는 토픽
export SUBSCRIPTION=wm-detect-push                                   # 알림을 Cloud Run으로 전달하는 push 구독
export RUNTIME_SA=wm-api@$PROJECT_ID.iam.gserviceaccount.com         # Cloud Run 서비스가 쓰는 서비스 계정
export PUSH_SA=wm-push-invoker@$PROJECT_ID.iam.gserviceaccount.com   # Pub/Sub이 Cloud Run을 부를 때 쓰는 서비스 계정
export IMAGE_V2=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v2 # 2단계 이미지의 주소
export PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')   # 프로젝트 번호를 가져온다
export PUBSUB_AGENT=service-$PROJECT_NUMBER@gcp-sa-pubsub.iam.gserviceaccount.com               # Pub/Sub 서비스가 내부적으로 쓰는 계정(서비스 에이전트)
```

#### ① API 켜기

```bash
gcloud services enable \
  storage.googleapis.com \
  pubsub.googleapis.com \
  firestore.googleapis.com \
  iamcredentials.googleapis.com      # Cloud Storage, Pub/Sub, Firestore, 그리고 signed URL 서명에 쓰는 IAM Credentials API를 켠다
```

#### ② 버킷

```bash
gcloud storage buckets create gs://$BUCKET \
  --location=$REGION \
  --uniform-bucket-level-access \
  --public-access-prevention \
  --soft-delete-duration=0 \
  --lifecycle-file=deploy/bucket-lifecycle.json     # 서울 리전에 비공개 버킷을 만들고, 올라온 지 하루 지난 파일은 자동으로 지우게 한다
```

| 옵션 | 뜻 |
|---|---|
| `--uniform-bucket-level-access` | 파일마다 따로 권한(ACL)을 주는 옛 방식을 끄고 버킷 단위 IAM만 쓴다 |
| `--public-access-prevention` | 실수로라도 이 버킷을 인터넷에 공개할 수 없게 막는다 |
| `--soft-delete-duration=0` | 지운 파일을 7일간 보관하는 기본 기능을 끈다. 켜 두면 지운 파일에도 보관 요금이 붙는다 |
| `--lifecycle-file` | 올라온 지 1일이 지난 파일을 지우는 규칙. 검출이 끝난 파일을 쌓아 두지 않는다 |

#### ③ Firestore

```bash
gcloud firestore databases create --location=$REGION    # 서울 리전에 기본 데이터베이스 "(default)"를 Native 모드로 만든다
gcloud firestore fields ttls update expire_at \
  --collection-group=jobs --enable-ttl                  # jobs 컬렉션에서 expire_at 시각이 지난 문서를 자동으로 지우게 한다
```

데이터베이스의 위치는 만든 뒤에 바꿀 수 없습니다. TTL 삭제는 만료 시각에 정확히 일어나지 않고 보통 하루 안에 처리됩니다.

#### ④ 서비스 계정과 최소 권한

지금까지 Cloud Run 서비스는 기본 서비스 계정으로 돌았습니다. 기본 계정은 권한이 넓으므로, 이 서비스 전용 계정을 만들어 필요한 것만 줍니다.

```bash
gcloud iam service-accounts create wm-api \
  --display-name="Watermark API runtime"               # Cloud Run 서비스가 쓸 계정을 만든다

gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
  --member=serviceAccount:$RUNTIME_SA \
  --role=roles/storage.objectCreator                   # 이 버킷에 파일을 "만들" 권한. signed URL로 올리는 사람은 이 계정의 권한으로 올린다

gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
  --member=serviceAccount:$RUNTIME_SA \
  --role=roles/storage.objectViewer                    # 이 버킷의 파일을 "읽을" 권한. 워커가 올라온 파일을 내려받는다

gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member=serviceAccount:$RUNTIME_SA \
  --role=roles/datastore.user                          # Firestore 문서를 읽고 쓸 권한 (역할 이름은 옛 이름 Datastore를 그대로 쓴다)

gcloud iam service-accounts add-iam-policy-binding $RUNTIME_SA \
  --member=serviceAccount:$RUNTIME_SA \
  --role=roles/iam.serviceAccountTokenCreator          # 이 계정이 "자기 이름으로 서명"할 권한. 키 파일 없이 signed URL을 만들 때 필요하다

gcloud iam service-accounts create wm-push-invoker \
  --display-name="Pub/Sub push invoker"                # Pub/Sub이 Cloud Run을 부를 때 내세울 계정을 만든다. 다른 권한은 주지 않는다
```

| 누구 | 어디에 | 역할 | 왜 |
|---|---|---|---|
| `wm-api` | 버킷 | `storage.objectCreator` | signed URL 업로드 |
| `wm-api` | 버킷 | `storage.objectViewer` | 워커의 내려받기 |
| `wm-api` | 프로젝트 | `datastore.user` | 작업 문서 읽기와 쓰기 |
| `wm-api` | 자기 자신 | `iam.serviceAccountTokenCreator` | signed URL 서명 (signBlob) |
| `wm-push-invoker` | Cloud Run 서비스 | `run.invoker` | push 요청 (아래 ⑤에서 부여) |
| Cloud Storage 서비스 에이전트 | 토픽 | `pubsub.publisher` | 버킷 알림 발행 (아래 ⑦의 명령이 자동으로 부여) |
| Pub/Sub 서비스 에이전트 | dead-letter 토픽, 구독 | `pubsub.publisher`, `pubsub.subscriber` | 계속 실패한 메시지 옮기기 (아래 ⑥) |

`objectCreator`에는 지우거나 덮어쓸 권한이 없습니다. 그래서 같은 주소로 두 번째 파일을 올려 첫 파일을 바꿔치기할 수 없습니다.
삭제 권한은 아무에게도 주지 않았고, 파일은 버킷의 자동 삭제 규칙이 지웁니다.

#### ⑤ 새 이미지 배포

```bash
gcloud builds submit --tag=$IMAGE_V2 .       # 2단계 코드를 Cloud Build로 빌드해 v2 태그로 저장한다

gcloud run deploy $SERVICE \
  --image=$IMAGE_V2 \
  --region=$REGION \
  --service-account=$RUNTIME_SA \
  --update-env-vars=WM_UPLOAD_BUCKET=$BUCKET  # 새 이미지로 바꾸고, 전용 서비스 계정을 붙이고, 버킷 이름을 알려 업로드 흐름을 켠다

export URL=$(gcloud run services describe $SERVICE --region=$REGION --format='value(status.url)')   # 서비스 주소를 가져온다

gcloud run services add-iam-policy-binding $SERVICE \
  --region=$REGION \
  --member=serviceAccount:$PUSH_SA \
  --role=roles/run.invoker                    # push용 계정이 이 서비스를 호출할 수 있게 한다
```

`--update-env-vars`는 적은 변수만 더하고 나머지(`WM_SECRET_KEY` 등)는 그대로 둡니다. 메모리와 동시 처리 수 같은 1단계 설정도 유지됩니다.

#### ⑥ 토픽과 구독

```bash
gcloud pubsub topics create $TOPIC             # 알림이 들어올 토픽을 만든다
gcloud pubsub topics create $DEAD_TOPIC        # 계속 실패한 알림을 옮겨 둘 토픽을 만든다
gcloud pubsub subscriptions create $DEAD_TOPIC-sub \
  --topic=$DEAD_TOPIC                          # 옮겨진 알림을 꺼내 볼 수 있게 pull 구독을 붙인다. 구독이 없는 토픽에 온 메시지는 사라진다

gcloud pubsub subscriptions create $SUBSCRIPTION \
  --topic=$TOPIC \
  --push-endpoint=$URL/internal/pubsub/push \
  --push-auth-service-account=$PUSH_SA \
  --push-auth-token-audience=$URL \
  --ack-deadline=60 \
  --min-retry-delay=10s \
  --max-retry-delay=600s \
  --dead-letter-topic=$DEAD_TOPIC \
  --max-delivery-attempts=5

gcloud pubsub topics add-iam-policy-binding $DEAD_TOPIC \
  --member=serviceAccount:$PUBSUB_AGENT \
  --role=roles/pubsub.publisher                # Pub/Sub이 실패한 메시지를 dead-letter 토픽에 넣을 수 있게 한다

gcloud pubsub subscriptions add-iam-policy-binding $SUBSCRIPTION \
  --member=serviceAccount:$PUBSUB_AGENT \
  --role=roles/pubsub.subscriber               # Pub/Sub이 옮긴 메시지를 원래 구독에서 지울 수 있게 한다
```

| 옵션 | 뜻 |
|---|---|
| `--push-endpoint` | 메시지를 보낼 주소. 이 옵션이 있으면 push 구독이 된다 |
| `--push-auth-service-account` | 요청에 이 계정 이름의 신원 토큰을 붙인다. 서비스가 비공개(`--no-allow-unauthenticated`)라 토큰 없이는 닿지 못한다 |
| `--push-auth-token-audience` | 토큰에 적는 "누구에게 보내는 것인지". 서비스 주소로 맞춘다 |
| `--ack-deadline=60` | 60초 안에 응답이 없으면 실패로 보고 다시 보낸다. Cloud Run의 요청 제한 시간과 같게 했다 |
| `--min-retry-delay`, `--max-retry-delay` | 실패하면 10초부터 최대 10분까지 간격을 늘려 가며 다시 보낸다 |
| `--dead-letter-topic`, `--max-delivery-attempts=5` | 다섯 번쯤 실패한 메시지는 dead-letter 토픽으로 옮기고 그만 보낸다. 횟수는 정확하지 않고 근사치다 |

토큰 검사는 Cloud Run이 합니다. 앱 코드에는 검증 로직이 없습니다.

#### ⑦ 버킷 알림

마지막에 겁니다. 이 순간부터 업로드가 검출로 이어집니다.

```bash
gcloud storage buckets notifications create gs://$BUCKET \
  --topic=$TOPIC \
  --event-types=OBJECT_FINALIZE \
  --object-prefix=uploads/           # uploads/ 아래에 파일이 온전히 올라올 때마다 토픽에 메시지를 내게 한다
```

이 명령은 Cloud Storage 서비스 에이전트에게 토픽 발행 권한이 없으면 함께 부여합니다.

### 8-5. 확인

```bash
TOKEN=$(gcloud auth print-identity-token) python3 scripts/upload_flow_test.py $URL   # 세 가지 파일을 올려 결과를 확인한다
gcloud storage ls gs://$BUCKET/uploads/                                              # 버킷에 올라온 파일을 본다
gcloud run services logs read $SERVICE --region=$REGION --limit=30                   # 서비스 로그에서 "작업 ...: done"을 찾는다
gcloud pubsub subscriptions pull $DEAD_TOPIC-sub --limit=5                           # 계속 실패해 옮겨진 알림이 있는지 본다 (없어야 정상)
```

작업 문서는 콘솔의 Firestore 메뉴에서 `jobs` 컬렉션을 열면 보입니다.

막히면 이렇게 좁혀 갑니다.

| 증상 | 볼 곳 |
|---|---|
| `/v1/uploads`가 500 | 서비스 로그. signBlob 권한 오류면 ④의 `serviceAccountTokenCreator`와 ①의 `iamcredentials` API |
| PUT이 403 `SignatureDoesNotMatch` | 올릴 때 보낸 헤더가 응답의 `upload.headers`와 같은지 |
| PUT이 400 | 파일이 `x-goog-content-length-range` 범위를 넘었는지 |
| 작업이 계속 `pending`, 서비스 로그에 push 요청이 없음 | `gcloud storage buckets notifications list gs://$BUCKET`로 알림이 걸렸는지, `gcloud pubsub subscriptions describe $SUBSCRIPTION`으로 주소가 맞는지 |
| 서비스 로그에 push 요청이 403 | ⑤의 `run.invoker`, ⑥의 `--push-auth-token-audience` |
| ⑥에서 서비스 에이전트 계정이 없다는 오류 | Pub/Sub을 처음 쓰는 프로젝트에서는 에이전트가 아직 안 만들어졌을 수 있다. 토픽을 만든 뒤 잠시 후 다시 실행 |

2021년 4월 8일 이전에 만든 프로젝트라면 Pub/Sub 서비스 에이전트에 `roles/iam.serviceAccountTokenCreator`를 따로 줘야 push 인증이 됩니다. 새 프로젝트는 필요 없습니다.

### 8-6. 비용이 생기는 지점

무료 한도는 Google Cloud 무료 프로그램 문서 기준입니다(2026년 12월 15일에 갱신된 페이지로 확인).

| 리소스 | 무료 한도 | 실습에서 |
|---|---|---|
| Cloud Storage | 월 5GB까지 무료지만 **미국 3개 리전만** 해당. 서울 버킷은 처음부터 과금 | 10MB 이하 파일이 하루 뒤 지워지므로 금액은 아주 작다. 자동 삭제 규칙과 `--soft-delete-duration=0`이 쌓이는 것을 막는다 |
| Pub/Sub | 월 10GiB 메시지 | 알림 하나가 1KB 안팎이라 한도에 닿지 않는다 |
| Firestore | 저장 1GiB, 하루 읽기 5만·쓰기 2만·삭제 2만 | 작업 하나에 쓰기 2번, 읽기는 조회 횟수만큼. TTL 삭제도 삭제 횟수에 들어간다 |
| Cloud Run | 1단계와 같은 한도를 함께 쓴다 | 업로드 하나에 push 요청 하나가 더해진다. 검출 시간만큼 CPU 시간이 든다 |
| Artifact Registry | 월 0.5GB 저장 | v1, v2 이미지가 쌓인다. 안 쓰는 태그는 지운다 |

조심할 곳은 두 군데입니다.

- **재시도 루프.** 서비스가 계속 500을 내면 Pub/Sub이 다시 보내고, 그때마다 Cloud Run 요청이 생깁니다. dead-letter 설정(⑥)이 이것을 다섯 번쯤에서 끊습니다. dead-letter 없이 구독을 만들면 메시지 보관 기간(기본 7일) 동안 계속 재시도합니다.
- **업로드 주소 남발.** `/v1/uploads`를 부를 수 있는 사람은 10MB짜리 업로드 권한을 얼마든지 받아 갈 수 있습니다. 지금은 서비스가 비공개라 내 계정만 부를 수 있습니다. 공개하기 전에 호출 횟수 제한이 필요합니다(3단계).

### 8-7. 정리

2단계에서 만든 것만 지우는 명령입니다. 프로젝트를 통째로 지울 거라면 4-10의 `gcloud projects delete` 하나로 충분합니다.

```bash
gcloud storage buckets notifications delete gs://$BUCKET            # 버킷 알림을 모두 지운다
gcloud pubsub subscriptions delete $SUBSCRIPTION $DEAD_TOPIC-sub    # 구독 두 개를 지운다
gcloud pubsub topics delete $TOPIC $DEAD_TOPIC                      # 토픽 두 개를 지운다
gcloud storage rm --recursive gs://$BUCKET                          # 버킷과 그 안의 파일을 지운다
gcloud firestore databases delete --database='(default)'            # Firestore 데이터베이스를 지운다
gcloud run services update $SERVICE --region=$REGION \
  --remove-env-vars=WM_UPLOAD_BUCKET                                # 서비스를 1단계 상태(업로드 흐름 꺼짐)로 되돌린다
gcloud iam service-accounts delete $PUSH_SA                         # push용 서비스 계정을 지운다
```

`wm-api` 계정은 Cloud Run 서비스가 쓰고 있으므로 서비스를 지운 뒤에 지웁니다(`gcloud iam service-accounts delete $RUNTIME_SA`).

### 8-8. 확인한 것과 못 한 것

2026년 12월 16일, 리눅스 컨테이너(파이썬 3.13)에서 확인했습니다.

**직접 돌려 확인한 것**

- 자동 테스트 85개 통과. 1단계의 34개는 그대로 통과합니다. 에뮬레이터 없이 돌리면 75개 통과에 10개 건너뜀입니다.
- 업로드 흐름 테스트: 워터마크가 든 이미지는 `done`과 메시지 복원, 원본은 `done`과 검출 안 됨, 이미지가 아닌 파일·너무 작은 이미지·한도를 넘는 파일·사라진 파일은 `failed`, 같은 알림을 다시 받으면 내려받지 않음, 저장소 장애 때는 500을 내고 작업은 `pending`으로 남았다가 재전달에서 `done`, 관계없는 알림은 무시.
- Firestore 구현을 Firestore 에뮬레이터에 붙여 확인: 문서가 그대로 읽히고, 끝난 작업은 두 번째 기록으로 덮이지 않음(트랜잭션).
- Cloud Storage 구현을 fake-gcs-server에 붙여 확인: 내려받기, 없는 파일, 한도를 넘는 파일.
- signed URL: 테스트 안에서 만든 임시 키로 실제 서명 코드를 돌려 주소의 모양을 확인. V4 서명, 유효 시간, 서명에 포함된 헤더(`content-type`, `host`, `x-goog-content-length-range`).
- 전체 흐름: 에뮬레이터 세 개(Cloud Storage → Pub/Sub → push → API → Firestore)를 띄우고 `upload_flow_test.py` 통과. 파이썬으로 바로 띄운 서버와, 메모리 1GB·CPU 1개로 제한한 컨테이너 양쪽에서 확인.
- `WM_UPLOAD_BUCKET` 없이 띄운 컨테이너에서 1단계 `smoke_test.sh` 통과.

**못 한 것**

- 실제 GCP. 8-4의 `gcloud` 명령은 실행해 보지 못했습니다. 명령과 옵션 이름은 gcloud 570.0.0의 도움말과 대조했고, 권한 구성은 공식 문서(8-10)와 대조했습니다.
- 실제 Cloud Storage가 signed URL을 받아 주는지. 에뮬레이터는 서명을 검사하지 않습니다. 특히 IAM signBlob으로 서명하는 경로(Cloud Run에서 쓰이는 경로)는 어떤 인자를 넘기는지까지만 테스트했고, 실제 호출은 해 보지 못했습니다.
- `x-goog-content-length-range`가 실제로 큰 파일을 막는지. 문서에는 PUT 요청에서 범위를 벗어나면 400을 돌려준다고 되어 있습니다.
- 실제 버킷 알림의 메시지. 코드는 문서에 적힌 속성(`eventType`, `bucketId`, `objectId`)을 읽습니다. 에뮬레이터가 보낸 알림으로는 동작했습니다.
- push 요청의 인증(신원 토큰, `run.invoker`)과 dead-letter 동작.
- 최소 권한이 실제로 충분하고 넘치지 않는지. 예를 들어 `objectCreator`만으로 같은 주소에 다시 올리기가 막히는지는 실제 버킷에서 확인해야 합니다.

### 8-9. 알려진 한계

3단계(보안과 운영)에서 다룰 것들입니다.

- API와 워커가 한 서비스, 한 서비스 계정입니다. 그래서 이 계정은 "올릴 권한"과 "읽을 권한"을 다 갖고 있고, 서비스를 호출할 수 있는 사람은 `/internal/pubsub/push`도 부를 수 있습니다. 같은 이미지를 서비스 두 개로 나눠 띄우면 권한을 쪼갤 수 있습니다.
- `--concurrency=1`이라 검출 중인 인스턴스는 조회 요청을 받지 못합니다. 인스턴스가 모두 검출 중이면 조회가 잠시 기다리거나 429를 받습니다.
- 인스턴스가 꽉 차서 push가 429를 받은 것도 전달 실패로 셉니다. 한꺼번에 많이 올리면 정상 메시지가 dead-letter로 갈 수 있습니다.
- 주소만 받고 올리지 않은 작업은 `pending`으로 남았다가 7일 뒤 TTL로 지워집니다.
- 브라우저에서 직접 올리려면 버킷에 CORS 설정이 필요합니다. 지금은 스크립트와 `curl`로만 올립니다.
- 작업 ID를 아는 사람은 결과를 볼 수 있습니다. ID가 무작위 128비트라 짐작할 수는 없지만, 사용자별 권한 확인은 없습니다.
- `WM_SECRET_KEY`는 여전히 환경 변수입니다.

### 8-10. 참고

- signed URL과 `x-goog-content-length-range` 헤더
  https://docs.cloud.google.com/storage/docs/xml-api/reference-headers
- push 구독의 인증
  https://docs.cloud.google.com/pubsub/docs/authenticate-push-subscriptions
- Cloud Run에서 Pub/Sub push 받기
  https://docs.cloud.google.com/run/docs/tutorials/pubsub
- dead-letter 토픽
  https://docs.cloud.google.com/pubsub/docs/dead-letter-topics
- 지운 파일 보관(soft delete)
  https://docs.cloud.google.com/storage/docs/soft-delete
- 무료 한도
  https://docs.cloud.google.com/free/docs/free-cloud-features
