# 워터마크 검출 실습

이미지에 보이지 않는 워터마크를 넣고, 올라온 이미지에 그 워터마크가 있는지 판정하는 작은 API 서버입니다.
Google Cloud 위에 단계별로 붙여 나갑니다.

- 1단계(1~7장): 검출 API를 만들어 로컬에서 돌려 보고, 컨테이너로 Cloud Run에 올립니다.
- 2단계(8장): 파일을 Cloud Storage에 직접 올리고, Pub/Sub으로 검출을 넘기고, 결과를 Firestore에 저장합니다.
- 3단계(9장): 서비스를 공개해도 버티도록 앱에 잠금(API 키, push 토큰 검증, 호출 제한, Secret Manager)을 넣고, 로그와 알림을 붙입니다.
- 4단계(공격 실험)는 이 위에 이어서 붙입니다.
- 텍스트 워터마크는 넣지 않았습니다. 공개 도구(MarkLLM 등)는 언어 모델을 함께 띄워야 해서 CPU 컨테이너에는 무겁습니다. GPU를 켜는 4단계에서 다루는 편이 맞습니다.

## 단계와 태그

각 단계가 끝난 커밋에 `stage-N` 태그를 답니다. 태그 목록만 보면 어디까지 진행됐는지 알 수 있습니다.

| 태그 | 단계 |
|---|---|
| `stage-1` | 검출 API |
| `stage-2` | 업로드 흐름 |
| `stage-3` | 보안과 운영 |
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
│   ├── gcp.py         2단계: Firestore와 Cloud Storage에 실제로 붙는 구현
│   ├── security.py    3단계: 삽입용 API 키 비교, push 토큰 검증
│   ├── limits.py      3단계: 주소별 호출 제한, 하루 상한 규칙
│   └── logs.py        3단계: Cloud Logging용 JSON 로그
├── tests/             자동 테스트 186개 (그중 13개는 에뮬레이터가 떠 있을 때만 돈다)
├── scripts/
│   ├── smoke_test.sh        떠 있는 서버에 실제 요청을 보내 1단계 API 확인
│   ├── upload_flow_test.py  떠 있는 서버에 실제 요청을 보내 2단계 흐름 확인
│   ├── security_check.py    떠 있는 서버에 실제 요청을 보내 3단계 잠금 확인
│   └── local_emulators.sh   로컬 에뮬레이터에 버킷, 토픽, 구독 만들기
├── deploy/bucket-lifecycle.json   버킷의 자동 삭제 규칙
├── deploy/alert-*.json            3단계: 알림 정책 세 개 (5xx, dead-letter, 거절된 요청)
├── docker-compose.yml      로컬 에뮬레이터 (Firestore, Pub/Sub, Cloud Storage)
├── samples/sample.jpg      시험용 이미지 (난수로 만든 그림)
├── Dockerfile
├── requirements.txt        실행용 패키지
└── requirements-dev.txt    테스트용 패키지
```

| 경로 | 하는 일 |
|---|---|
| `GET /health` | 서버가 살아 있는지 확인 |
| `POST /v1/embed` | 이미지(`image`)와 숫자(`message`, 0~65535)를 받아 워터마크가 든 PNG를 돌려줌. 3단계부터 `X-API-Key` 필요 |
| `POST /v1/detect` | 이미지(`image`)를 받아 워터마크 유무를 JSON으로 돌려줌 |
| `GET /docs` | 브라우저에서 직접 눌러 볼 수 있는 API 문서 |
| `POST /v1/uploads` | (2단계) 작업을 만들고 파일을 올릴 주소를 돌려줌 |
| `GET /v1/jobs/{job_id}` | (2단계) 작업 상태와 검출 결과를 돌려줌 |
| `POST /internal/pubsub/push` | (2단계) Pub/Sub이 "파일이 올라왔다"는 알림을 전달하는 곳. 3단계부터 앱이 토큰을 검증 |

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

2단계 설정은 8-2에, 3단계 설정(API 키, push 검증, 호출 제한 등)은 9-3에 있습니다.

## 3. 로컬에서 실행

### 파이썬으로 바로 실행

```bash
python3 -m venv .venv                      # 이 프로젝트 전용 파이썬 환경을 만든다
source .venv/bin/activate                  # 그 환경을 켠다
pip install -r requirements-dev.txt        # 서버와 테스트에 필요한 패키지를 설치한다
pip install --no-deps blind-watermark==0.4.4   # 워터마크 라이브러리만 따로 설치한다 (이유는 requirements.txt 주석 참고)
python -m pytest                           # 테스트를 돌린다 (에뮬레이터가 필요한 13개는 건너뛴다)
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

실제로 해 보며 드러난 주의점이 세 가지 있습니다.

- **새 프로젝트 직후의 권한 지연.** 프로젝트를 만들거나 API를 켜거나 권한을 준 직후에는 다음 명령이 `PERMISSION_DENIED`나 "API가 켜져 있지 않다"로 실패할 수 있습니다. 반영에 1~2분(길면 몇 분)이 걸립니다. 명령이 틀린 것이 아니니 잠시 뒤 같은 명령을 다시 실행합니다.
- **Windows의 Git Bash.** `gcloud`가 `gcloud.cmd`로 실행되면서, 띄어쓰기가 든 인자(`--display-name="Watermark API runtime"` 같은 것)가 쪼개져 오류가 납니다. 그래서 이 문서의 명령은 띄어쓰기 없는 값으로 적었습니다. 직접 값을 바꿔 넣을 때도 띄어쓰기를 피하거나, 그 명령만 PowerShell이나 Cloud Shell에서 실행합니다.
- **확인 스크립트의 파이썬 버전.** `scripts/` 아래의 파이썬 스크립트는 파이썬 3.8 이상에서 돕니다. Windows에서는 `python3` 대신 `python`이나 `py -3`으로 실행합니다.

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

비밀키를 환경 변수로 넘기는 것은 1단계의 임시 방편입니다. 서비스 설정을 볼 수 있는 사람은 값을 볼 수 있습니다. 3단계(9-5)에서 Secret Manager로 옮깁니다.
3단계 이미지는 Cloud Run에서 `WM_SECRET_KEY` 없이는 뜨지 않습니다.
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
python -m pytest                                            # 위 환경 변수가 있으면 건너뛰던 13개까지 186개가 모두 돈다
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
  --display-name=wm-api-runtime                        # Cloud Run 서비스가 쓸 계정을 만든다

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
  --display-name=wm-push-invoker                       # Pub/Sub이 Cloud Run을 부를 때 내세울 계정을 만든다. 다른 권한은 주지 않는다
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

2단계에서는 토큰 검사를 Cloud Run에만 맡깁니다. 서비스를 공개하면 이 검사가 사라지므로, 3단계(9-2)에서 앱이 직접 검증합니다.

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
TOKEN=$(gcloud auth print-identity-token) python3 scripts/upload_flow_test.py $URL   # 세 가지 파일을 올려 결과를 확인한다 (파이썬 3.8 이상)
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
- **업로드 주소 남발.** `/v1/uploads`를 부를 수 있는 사람은 10MB짜리 업로드 권한을 얼마든지 받아 갈 수 있습니다. 서비스가 비공개인 동안은 내 계정만 부를 수 있습니다. 공개하려면 호출 횟수 제한이 필요하고, 3단계(9-2)에서 넣었습니다.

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

2단계 시점의 한계입니다. 3단계에서 어떻게 됐는지는 각 줄 끝에 적었습니다.

- API와 워커가 한 서비스, 한 서비스 계정입니다. 그래서 이 계정은 "올릴 권한"과 "읽을 권한"을 다 갖고 있고, 서비스를 호출할 수 있는 사람은 `/internal/pubsub/push`도 부를 수 있습니다. 같은 이미지를 서비스 두 개로 나눠 띄우면 권한을 쪼갤 수 있습니다. → push는 앱이 토큰을 검증하고(9-2), 나누는 방법은 9-8.
- `--concurrency=1`이라 검출 중인 인스턴스는 조회 요청을 받지 못합니다. 인스턴스가 모두 검출 중이면 조회가 잠시 기다리거나 429를 받습니다.
- 인스턴스가 꽉 차서 push가 429를 받은 것도 전달 실패로 셉니다. 한꺼번에 많이 올리면 정상 메시지가 dead-letter로 갈 수 있습니다.
- 주소만 받고 올리지 않은 작업은 `pending`으로 남았다가 7일 뒤 TTL로 지워집니다.
- 브라우저에서 직접 올리려면 버킷에 CORS 설정이 필요합니다. 지금은 스크립트와 `curl`로만 올립니다.
- 작업 ID를 아는 사람은 결과를 볼 수 있습니다. ID가 무작위 128비트라 짐작할 수는 없지만, 사용자별 권한 확인은 없습니다. → 그대로(9-13).
- `WM_SECRET_KEY`는 여전히 환경 변수입니다. → Secret Manager로 옮김(9-5).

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

## 9. 3단계: 보안과 운영

2단계까지는 "누가 부를 수 있는가"를 Cloud Run의 IAM(`--no-allow-unauthenticated`) 하나에 맡겼습니다.
그 문을 열어 서비스를 공개하면(`allUsers`에게 `run.invoker`) 삽입, 업로드 주소 발급, push 주소까지 한꺼번에 열립니다.
3단계는 서비스가 공개돼 있어도 버틸 수 있게 앱에 잠금을 넣고, 무슨 일이 일어나는지 볼 수 있게 로그와 알림을 붙입니다.

이 단계에서 넣은 것은 여덟 가지입니다.

| | 넣은 것 | 어디에 |
|---|---|---|
| 보안 | 비밀키를 Secret Manager에서 받기. Cloud Run에서 개발용 키로는 뜨지 않음 | `app/config.py`, 9-5 ② |
| 보안 | push 요청의 토큰을 앱이 직접 검증 | `app/security.py` |
| 보안 | 삽입(`/v1/embed`)에 API 키 | `app/security.py`, `app/main.py` |
| 보안 | 호출 제한: 주소(IP)별 분당 횟수, 업로드 주소의 하루 상한 | `app/limits.py`, `app/gcp.py` |
| 보안 | (선택) API와 워커를 다른 서비스로 나누기 | `WM_ROLE`, 9-8 |
| 운영 | Cloud Logging이 알아보는 JSON 로그와 사건 이름 | `app/logs.py` |
| 운영 | 로그 기반 지표, 알림 정책 세 개, 가동 확인 | `deploy/alert-*.json`, 9-7 |
| 운영 | 잠금이 걸렸는지 확인하는 스크립트 | `scripts/security_check.py` |

넣지 않은 것은 9-13에 적었습니다.

### 9-1. 무엇을 막는가

| 위험 | 2단계까지 | 3단계 |
|---|---|---|
| 아무나 삽입을 불러 우리 워터마크가 찍힌 이미지를 만든다. 그러면 "검출됨"이 아무 뜻도 없어진다 | IAM만 | `X-API-Key`가 맞아야 삽입한다 |
| 아무나 push 주소를 불러 "파일이 올라왔다"는 가짜 알림을 넣는다 | IAM만 | 토큰이 우리 구독의 서비스 계정 것인지 앱이 확인한다 |
| 업로드 주소를 계속 받아 가거나 검출을 계속 불러 요금을 쓰게 한다 | IAM만 | 주소별 분당 제한, 업로드 주소 하루 상한, `--max-instances` |
| 서비스 설정을 볼 수 있는 사람이 비밀키를 본다 | 환경 변수에 그대로 | Secret Manager에 두고 서비스 계정에만 읽기 권한 |
| 설정을 빠뜨린 채 배포해서 잠금 없이 열린다 | 해당 없음 | Cloud Run 위에서는 설정이 없으면 여는 대신 닫는다 |
| 문제가 생겨도 모른다 | 로그를 직접 읽어야 함 | 사건별 로그, 지표, 알림 |

마지막에서 두 번째 줄이 이 단계의 원칙입니다. 로컬에서는 편하게 열어 두고, Cloud Run 위에서는 닫아 두는 쪽을 기본으로 합니다.
Cloud Run은 컨테이너에 `K_SERVICE` 환경 변수를 항상 넣어 주므로, 앱은 그 값으로 자기가 Cloud Run 위인지 압니다.

| 설정이 없을 때 | 로컬 | Cloud Run |
|---|---|---|
| `WM_SECRET_KEY` | 개발용 키로 뜨고 경고 | 서버가 뜨지 않음 |
| `WM_EMBED_API_KEY` | 삽입이 열려 있고 경고 | 삽입이 503 |
| `WM_PUSH_SERVICE_ACCOUNT`, `WM_PUSH_AUDIENCE` | push가 열려 있음(에뮬레이터는 토큰을 붙이지 않는다) | push가 503 |

### 9-2. 달라진 동작

| 경로 | 달라진 점 |
|---|---|
| `POST /v1/embed` | `X-API-Key` 헤더가 필요. 없거나 틀리면 401 |
| `POST /v1/detect` | 그대로 열려 있음. 호출 제한만 걸림 |
| `POST /v1/uploads` | 호출 제한과 하루 상한. 상한을 넘으면 429 |
| `GET /v1/jobs/{job_id}` | 호출 제한(조회용, 더 넉넉함) |
| `POST /internal/pubsub/push` | `Authorization: Bearer <토큰>`을 앱이 검증. 통과하지 못하면 401. 호출 제한은 걸지 않음 |
| `GET /health` | 그대로 |

```bash
curl -H "X-API-Key: $API_KEY" -F "image=@samples/sample.jpg" -F "message=1234" -o marked.png $URL/v1/embed   # 키를 실어 삽입한다
```

`/docs` 화면에서는 오른쪽 위 Authorize 단추에 키를 넣으면 삽입을 눌러 볼 수 있습니다.

**push 토큰 검증.** 구독에 `--push-auth-service-account`를 주면 Pub/Sub은 요청마다 Google이 서명한 토큰(JWT)을 붙입니다. 앱은 세 가지를 봅니다.

1. 서명이 Google의 공개 키로 확인되는가. 지어낸 토큰이 아닌지 봅니다.
2. 만료되지 않았고, 수신자(`aud`)가 우리인가. 다른 서비스에 보낸 토큰을 주워 온 것이 아닌지 봅니다.
3. 서비스 계정(`email`)이 우리 구독에 지정한 계정인가.

3번이 핵심입니다. Google 계정만 있으면 누구나 1번과 2번을 통과하는 토큰을 만들 수 있습니다(`gcloud auth print-identity-token --audiences=...`).
거절한 이유는 로그에만 남기고 응답에는 "인증에 실패했습니다"만 돌려줍니다.

**호출 제한.** 두 겹입니다.

- 주소별 분당 제한. 삽입, 검출, 업로드 시작을 합쳐 한 주소에서 1분에 30번, 결과 조회는 120번입니다. 넘으면 429와 `Retry-After`(초)를 돌려줍니다. 거절된 요청도 횟수에 들어가므로 키를 이것저것 넣어 보는 것도 여기에 걸립니다.
- 업로드 주소의 하루 상한. 모든 주소를 합쳐 하루(UTC) 500개입니다. Firestore 문서 `usage/uploads-<날짜>`에 트랜잭션으로 셉니다.

분당 제한은 인스턴스의 메모리에 셉니다. 인스턴스가 둘이면 최대 두 배까지 통과하고, 인스턴스가 새로 뜨면 0부터 다시 셉니다. 정확한 한도가 아니라 한 주소가 쏟아붓는 것을 막는 장치입니다.
여러 주소에서 나눠 보내는 것은 이 제한으로 막지 못합니다. 그쪽의 상한은 하루 상한과 `--max-instances=2`, 예산 알림입니다.

클라이언트 주소는 `X-Forwarded-For` 헤더의 맨 뒤 값으로 봅니다. 앞쪽 값은 보내는 사람이 마음대로 써넣을 수 있고, 맨 뒤는 Cloud Run의 프록시가 붙입니다.
이 동작은 공식 문서가 아니라 Google 개발자 포럼의 글로 확인한 것이라, 9-6에서 실제 로그의 `client_ip`가 내 주소로 찍히는지 한 번 봐야 합니다. 앞에 부하 분산기를 두면 `WM_TRUSTED_PROXY_HOPS`를 그 수만큼 늘립니다.

### 9-3. 설정 (환경 변수)

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `WM_EMBED_API_KEY` | 없음 | 삽입에 필요한 API 키. Secret Manager에서 넘긴다 |
| `WM_PUSH_SERVICE_ACCOUNT` | 없음 | push 토큰에 적혀 있어야 하는 서비스 계정. 구독의 `--push-auth-service-account` 값 |
| `WM_PUSH_AUDIENCE` | 없음 | push 토큰에 적혀 있어야 하는 수신자. 구독의 `--push-auth-token-audience` 값. 위 값과 둘 다 주거나 둘 다 비운다 |
| `WM_PUSH_SIGNATURE` | `verify` | `verify`는 앱이 서명을 검증한다. `cloud-run`은 비공개 서비스에서 Cloud Run이 지우고 넘긴 서명을 믿는다(9-5 ⑤) |
| `WM_RATE_LIMIT_PER_MINUTE` | `30` | 한 주소가 1분에 보낼 수 있는 삽입·검출·업로드 시작 요청 수. 0이면 제한 없음 |
| `WM_READ_RATE_LIMIT_PER_MINUTE` | `120` | 한 주소가 1분에 보낼 수 있는 결과 조회 수. 0이면 제한 없음 |
| `WM_DAILY_UPLOAD_LIMIT` | `500` | 하루(UTC)에 발급하는 업로드 주소의 전체 상한. 0이면 제한 없음 |
| `WM_USAGE_COLLECTION` | `usage` | 하루 발급 수를 세는 Firestore 컬렉션 |
| `WM_TRUSTED_PROXY_HOPS` | `1` | `X-Forwarded-For`의 뒤에서 몇 번째 값을 클라이언트 주소로 볼지 |
| `WM_ROLE` | `all` | `all`은 모든 경로, `api`는 push를 뺀 경로, `worker`는 push와 `/health`만 |
| `WM_LOG_FORMAT` | 로컬 `text`, Cloud Run `json` | 로그 형식 |
| `GOOGLE_CLOUD_PROJECT` | 없음 | 프로젝트 ID. 로그를 요청 추적(trace)과 묶는 데 쓴다 |

### 9-4. 로컬에서 확인

```bash
python -m pytest                                       # 3단계 테스트까지 돈다 (에뮬레이터가 필요한 것은 건너뛴다)

WM_EMBED_API_KEY=local-key WM_RATE_LIMIT_PER_MINUTE=10 \
  uvicorn app.main:app --port 8080                     # 삽입에 키를 걸고, 호출 제한을 분당 10번으로 낮춰 띄운다
```

다른 터미널에서 확인합니다.

```bash
API_KEY=local-key python3 scripts/security_check.py http://localhost:8080 --rate-limit   # 잠금 확인. 아래 설명 참고
API_KEY=local-key bash scripts/smoke_test.sh http://localhost:8080                       # 1분 뒤에. 키를 실어 삽입 → 검출을 확인한다
```

로컬에는 push 검증 설정이 없으므로 `security_check.py`의 2번(push)은 "실패"로 나오는 것이 맞습니다. 로컬에서는 열려 있다는 뜻입니다.
push 검증은 실제 토큰이 있어야 하므로 로컬에서는 자동 테스트(`tests/test_security.py`)로만 확인합니다. 테스트 안에서 임시 키로 진짜 JWT를 서명해 검증 코드를 그대로 돌립니다.

에뮬레이터(8-3)를 띄운 채로도 그대로 동작합니다. 하루 상한은 Firestore 에뮬레이터에 셉니다.

Cloud Run에서와 같은 "닫아 두기"를 로컬에서 보려면 `K_SERVICE`를 넣어 띄웁니다.

```bash
K_SERVICE=local uvicorn app.main:app --port 8080                           # 개발용 키라서 뜨지 않고 이유를 알려 준다
K_SERVICE=local WM_SECRET_KEY=some-key uvicorn app.main:app --port 8080    # 뜨지만 삽입은 503 (API 키가 없어서)
```

### 9-5. GCP에 적용하기

8장까지 마친 상태에서 시작합니다. 4-1과 8-4 ⓪의 변수가 설정돼 있어야 합니다.
순서가 중요합니다. 비밀과 권한을 먼저 만들고(①~③), 새 이미지를 배포한 뒤(④), 곧바로 확인합니다(9-6).

#### ⓪ 변수

```bash
export IMAGE_V3=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v3   # 3단계 이미지의 주소
export PUSH_AUDIENCE=$(gcloud pubsub subscriptions describe $SUBSCRIPTION \
  --format='value(pushConfig.oidcToken.audience)')                      # 구독에 적어 둔 수신자 값을 그대로 가져온다
echo $PUSH_AUDIENCE                                                     # 서비스 주소가 찍혀야 한다. 비어 있으면 8-4 ⑥의 구독 설정을 확인한다
```

`WM_PUSH_AUDIENCE`는 서비스 주소를 새로 조회해 넣지 말고 구독에 적힌 값을 그대로 씁니다. 토큰의 `aud`는 구독에 적힌 글자 그대로 오기 때문입니다.

#### ① Secret Manager 켜고 비밀 만들기

```bash
gcloud services enable secretmanager.googleapis.com     # Secret Manager API를 켠다

printf %s "$WM_SECRET_KEY" | gcloud secrets create wm-secret-key \
  --replication-policy=automatic --data-file=-          # 지금 쓰고 있는 비밀키를 비밀 "wm-secret-key"의 1번 버전으로 넣는다

openssl rand -hex 32 | tr -d '\n' | gcloud secrets create wm-embed-api-key \
  --replication-policy=automatic --data-file=-          # 삽입용 API 키를 새로 만들어 비밀 "wm-embed-api-key"에 넣는다
```

`WM_SECRET_KEY` 변수에는 4-7에서 만든 값이 들어 있어야 합니다. 다른 값을 넣으면 지금까지 넣은 워터마크가 검출되지 않습니다.
값을 잃어버렸다면 서비스 설정에서 볼 수 있습니다.

```bash
gcloud run services describe $SERVICE --region=$REGION --format=yaml | grep -A1 WM_SECRET_KEY   # 지금 환경 변수로 들어 있는 값을 본다
```

`printf %s`와 `tr -d '\n'`은 값 끝에 줄바꿈이 붙지 않게 합니다. 줄바꿈이 붙으면 그것까지 키의 일부가 됩니다.

#### ② 서비스 계정에 비밀을 읽을 권한 주기

```bash
gcloud secrets add-iam-policy-binding wm-secret-key \
  --member=serviceAccount:$RUNTIME_SA \
  --role=roles/secretmanager.secretAccessor             # 서비스 계정이 이 비밀의 값을 읽을 수 있게 한다

gcloud secrets add-iam-policy-binding wm-embed-api-key \
  --member=serviceAccount:$RUNTIME_SA \
  --role=roles/secretmanager.secretAccessor             # 위와 같다. 프로젝트 전체가 아니라 비밀 하나하나에 준다
```

#### ③ 하루 상한 문서의 자동 삭제

```bash
gcloud firestore fields ttls update expire_at \
  --collection-group=usage --enable-ttl                 # usage 컬렉션에서 expire_at 시각이 지난 문서(지난 날짜의 계수기)를 지우게 한다
```

#### ④ 새 이미지 배포

```bash
gcloud builds submit --tag=$IMAGE_V3 .                  # 3단계 코드를 빌드해 v3 태그로 저장한다

gcloud run deploy $SERVICE \
  --image=$IMAGE_V3 \
  --region=$REGION \
  --remove-env-vars=WM_SECRET_KEY \
  --update-secrets=WM_SECRET_KEY=wm-secret-key:1,WM_EMBED_API_KEY=wm-embed-api-key:1 \
  --update-env-vars=WM_PUSH_SERVICE_ACCOUNT=$PUSH_SA,WM_PUSH_AUDIENCE=$PUSH_AUDIENCE,GOOGLE_CLOUD_PROJECT=$PROJECT_ID
```

| 옵션 | 뜻 |
|---|---|
| `--remove-env-vars=WM_SECRET_KEY` | 환경 변수에 그대로 적혀 있던 비밀키를 지운다 |
| `--update-secrets` | 같은 이름의 환경 변수를 Secret Manager의 값으로 채운다. `이름=비밀:버전` 꼴이다 |
| `--update-env-vars` | push 검증에 쓸 서비스 계정과 수신자, 프로젝트 ID를 알려 준다 |

버전을 `latest`가 아니라 `1`로 고정했습니다. 환경 변수로 넘기는 비밀은 인스턴스가 뜰 때 한 번 읽습니다.
`latest`로 두면 비밀에 새 버전을 넣은 뒤 새로 뜨는 인스턴스만 새 키를 쓰게 되어, 인스턴스마다 키가 다른 순간이 생깁니다.

이 명령이 "환경 변수 `WM_SECRET_KEY`의 종류를 바꿀 수 없다"는 오류로 거절되면 두 번에 나눕니다.
먼저 지금 이미지(v2)에서 `--remove-env-vars=WM_SECRET_KEY --update-secrets=WM_SECRET_KEY=wm-secret-key:1`만 실행하고, 그다음 위 명령에서 `--remove-env-vars` 줄을 빼고 실행합니다.

배포 직후부터 삽입에는 API 키가 필요합니다. 키는 이렇게 꺼냅니다.

```bash
export API_KEY=$(gcloud secrets versions access 1 --secret=wm-embed-api-key)   # 삽입용 API 키를 읽어 변수에 넣는다 (화면에 찍지 않는다)
```

#### ⑤ 서비스를 공개로 둘지 비공개로 둘지

두 경우에 push 토큰이 앱에 도착하는 모양이 다릅니다.

| 서비스 | Cloud Run이 하는 일 | 앱 설정 |
|---|---|---|
| 공개 (`allUsers`에게 `run.invoker`) | 토큰을 검사하지 않고 그대로 넘긴다 | `WM_PUSH_SIGNATURE=verify` (기본값). 앱이 서명까지 검증한다 |
| 비공개 (`--no-allow-unauthenticated`) | 토큰과 호출 권한을 먼저 검사하고, 컨테이너에는 서명 자리를 `SIGNATURE_REMOVED_BY_GOOGLE`로 바꿔 넘긴다 | `WM_PUSH_SIGNATURE=cloud-run`. 앱은 서명 없이 수신자와 서비스 계정만 확인한다 |

비공개로 되돌릴 때는 두 가지를 함께 바꿉니다.

```bash
gcloud run services remove-iam-policy-binding $SERVICE --region=$REGION \
  --member=allUsers --role=roles/run.invoker                               # 아무나 부를 수 있게 한 권한을 거둔다

gcloud run services update $SERVICE --region=$REGION \
  --update-env-vars=WM_PUSH_SIGNATURE=cloud-run                            # Cloud Run이 서명을 지우고 넘긴 토큰을 받아들이게 한다
```

공개 서비스에서 `cloud-run`을 켜면 안 됩니다. 서명 자리에 그 글자를 써넣은 가짜 토큰이 통과합니다.
비공개 서비스에서 서명이 지워져 온다는 것은 Cloud Run 문제 해결 문서의 설명을 따른 것이고, push 토큰에도 그대로 적용되는지는 실제로 확인하지 못했습니다(9-12). 그래서 어느 쪽이든 9-6으로 바로 확인합니다.

### 9-6. 확인

```bash
python3 scripts/security_check.py $URL                                # 키 없는 삽입과 토큰 없는 push가 401인지 본다
API_KEY=$API_KEY python3 scripts/security_check.py $URL --storage     # 올바른 키로 삽입, 버킷의 크기 제한과 덮어쓰기 차단까지 본다
API_KEY=$API_KEY python3 scripts/upload_flow_test.py $URL             # 업로드 → 검출 → 결과가 여전히 끝까지 도는지 본다 (push 검증을 통과한다는 뜻)
python3 scripts/security_check.py $URL --rate-limit                   # 맨 마지막에. 429가 나는지 본다. 끝난 뒤 1분쯤은 같은 주소에서 429가 난다
```

서비스가 비공개라면 각 명령 앞에 `TOKEN=$(gcloud auth print-identity-token)`을 붙입니다.
`--storage`는 8-8에서 확인하지 못한 두 가지(한도를 넘는 파일, 같은 주소로 다시 올리기)를 실제 버킷에서 확인합니다. 10MB 남짓을 한 번 올립니다.

로그에서 사건을 찾아봅니다.

```bash
gcloud logging read 'jsonPayload.event:*' --limit=20 --freshness=1h \
  --format='table(timestamp,severity,jsonPayload.event,jsonPayload.client_ip,jsonPayload.reason)'   # 최근 1시간의 사건 로그를 표로 본다
```

`rate_limited` 줄의 `client_ip`가 내 공인 IP와 같은지 봅니다(`curl -s https://api.ipify.org`로 내 주소를 볼 수 있습니다). 다르면 9-2의 주소 판별이 맞지 않는 것입니다.

막히면 이렇게 좁혀 갑니다.

| 증상 | 볼 곳 |
|---|---|
| 배포가 실패하고 로그에 "개발용 기본 키로 띄울 수 없습니다" | `WM_SECRET_KEY`가 비밀에서 넘어오지 않았다. ④의 `--update-secrets`와 ②의 권한 |
| 배포가 실패하고 "Permission denied on secret" | ②의 `secretAccessor`. 권한을 준 직후라면 1~2분 뒤 다시 시도 |
| 삽입이 503 | `WM_EMBED_API_KEY`가 없다. ④ |
| 작업이 계속 `pending`이고 로그에 `push_auth_not_configured` | `WM_PUSH_SERVICE_ACCOUNT`, `WM_PUSH_AUDIENCE`가 없다. ④ |
| 작업이 계속 `pending`이고 로그에 `push_denied` | `jsonPayload.reason`을 읽는다. "다른 수신자"면 `WM_PUSH_AUDIENCE`가 구독의 값과 다르다. "서비스 계정"이면 `WM_PUSH_SERVICE_ACCOUNT`가 다르다. "서명이 지워진 토큰"이면 ⑤ |
| `/v1/uploads`가 500 | 하루 상한을 세는 Firestore 쓰기가 실패했을 수 있다. 서비스 로그와 8-4 ④의 `datastore.user` |

`push_denied`가 계속 나는 동안 Pub/Sub은 다시 보내다가 다섯 번쯤에서 그 알림을 dead-letter로 옮깁니다. 설정을 고친 뒤에는 그 파일을 다시 올려야 합니다.

### 9-7. 로그와 알림

#### 구조화 로그

Cloud Run은 컨테이너가 표준 출력에 쓴 것을 Cloud Logging에 모읍니다. 한 줄이 JSON이면 필드를 알아봅니다.

```json
{"severity": "WARNING", "message": "push 요청을 거절했습니다", "logger": "watermark",
 "event": "push_denied", "reason": "구독에 지정한 서비스 계정의 토큰이 아닙니다",
 "logging.googleapis.com/trace": "projects/wm-practice-abc123/traces/0af7651916cd43dd8448eb211c80319c"}
```

- `severity`는 콘솔에서 색과 필터로 쓰입니다.
- `logging.googleapis.com/trace`가 있으면 콘솔이 같은 요청에서 나온 로그를 Cloud Run의 요청 로그 아래에 묶어 보여 줍니다. Cloud Run이 요청마다 붙이는 `X-Cloud-Trace-Context` 헤더에서 가져옵니다.
- `event`는 이 프로젝트가 붙인 사건 이름입니다.

| `event` | 수준 | 언제 |
|---|---|---|
| `job_finished` | INFO | 검출이 끝남. `job_id`, `status` |
| `embed_denied` | WARNING | 키가 없거나 틀린 삽입 요청. `client_ip` |
| `push_denied` | WARNING | 검증을 통과하지 못한 push 요청. `reason` |
| `rate_limited` | WARNING | 분당 제한에 걸림. `client_ip`, `kind`, `path` |
| `upload_quota_exhausted` | WARNING | 업로드 주소의 하루 상한을 다 씀 |
| `push_auth_not_configured` | ERROR | Cloud Run 위인데 push 검증 설정이 없음 |

API 키와 토큰의 값은 로그에 남기지 않습니다.

#### 로그 기반 지표

로그를 세어 지표로 만들면 그래프를 그리고 알림을 걸 수 있습니다.

```bash
gcloud logging metrics create wm_denied \
  --description=denied-requests \
  --log-filter='jsonPayload.event=~"^(embed_denied|push_denied|rate_limited)$"'   # 거절된 요청의 로그를 세는 지표를 만든다
```

필터에 띄어쓰기가 없게 쓴 것은 Windows의 Git Bash 때문입니다(4장 첫머리의 주의 참고).

#### 알림 정책

알림을 받을 곳(알림 채널)을 먼저 만듭니다. 콘솔의 Monitoring → Alerting → Edit notification channels에서 이메일을 추가합니다.
gcloud 명령은 정식 명령 묶음에 없어서(570.0.0 기준) 콘솔로 안내합니다. 만든 채널의 이름은 이렇게 봅니다.

```bash
gcloud beta monitoring channels list --format='value(name,displayName)'   # 알림 채널의 이름(projects/.../notificationChannels/숫자)을 본다
export CHANNEL=projects/$PROJECT_ID/notificationChannels/1234567890        # 위에서 본 이름을 넣는다
```

`beta` 명령이 설치돼 있지 않으면 콘솔의 채널 목록에서 이름을 복사합니다.

```bash
gcloud monitoring policies create --policy-from-file=deploy/alert-5xx.json \
  --notification-channels=$CHANNEL          # 5분 동안 5xx 응답이 5건을 넘으면 알린다

gcloud monitoring policies create --policy-from-file=deploy/alert-dead-letter.json \
  --notification-channels=$CHANNEL          # dead-letter 구독에 처리 안 된 알림이 하나라도 있으면 알린다

gcloud monitoring policies create --policy-from-file=deploy/alert-denied.json \
  --notification-channels=$CHANNEL          # 5분 동안 거절된 요청이 50건을 넘으면 알린다
```

세 파일에는 서비스 이름 `watermark-api`와 구독 이름 `wm-uploads-dead-sub`가 적혀 있습니다. 다른 이름을 썼다면 파일을 고칩니다.
`alert-denied.json`은 위의 `wm_denied` 지표를 씁니다. 지표를 만든 직후에는 "지표를 찾을 수 없다"고 거절될 수 있습니다. 거절된 요청을 한 번 만들고(예: 키 없이 삽입) 몇 분 뒤 다시 실행합니다.

| 알림 | 무엇을 뜻하나 | 먼저 볼 것 |
|---|---|---|
| 5xx 응답 | 서버가 요청을 처리하지 못한다 | `gcloud run services logs read $SERVICE --region=$REGION --limit=50` |
| dead-letter | 검출에 계속 실패해 포기한 알림이 있다 | 아래 "dead-letter 살펴보기" |
| 거절된 요청 | 누가 키나 토큰을 넣어 보고 있거나, 한 주소가 쏟아붓고 있거나, push 설정이 어긋났다 | 9-6의 `gcloud logging read` |

#### 가동 확인 (선택)

```bash
gcloud monitoring uptime create wm-health \
  --resource-type=uptime-url \
  --resource-labels=host=${URL#https://},project_id=$PROJECT_ID \
  --protocol=https --path=/health --period=15     # 15분마다 바깥에서 /health를 불러 본다
```

서비스가 공개일 때만 됩니다. 비공개 서비스는 확인 요청이 403을 받습니다.
가동 확인은 여러 지역에서 따로 부르므로(최소 3곳) 그때마다 인스턴스가 깨어납니다. 요청이 없으면 0개로 줄어드는 Cloud Run의 이점이 줄어드니, 실습에서는 꼭 필요할 때만 켭니다.

#### dead-letter 살펴보기

```bash
gcloud pubsub subscriptions pull $DEAD_TOPIC-sub --limit=10 \
  --format='table(message.attributes.objectId,message.attributes.eventType,message.publishTime)'   # 옮겨진 알림이 어떤 파일의 것인지 본다 (꺼내기만 하고 지우지 않는다)

gcloud pubsub subscriptions pull $DEAD_TOPIC-sub --limit=10 --auto-ack    # 원인을 찾은 뒤 지운다
```

`objectId`가 `uploads/<작업 ID>`입니다. 그 작업 ID로 서비스 로그를 찾으면 왜 실패했는지 보입니다.
옮겨진 알림은 다시 처리되지 않습니다. 그 작업은 `pending`으로 남았다가 7일 뒤 지워지므로, 원인을 고친 뒤 파일을 다시 올립니다.

dead-letter로 실제로 옮겨지는지는 임시 구독으로 볼 수 있습니다. 없는 주소로 보내는 구독을 하나 만들고 메시지를 하나 넣습니다.

```bash
gcloud pubsub topics create wm-dead-test                          # 실험용 토픽을 만든다
gcloud pubsub subscriptions create wm-dead-test-push \
  --topic=wm-dead-test \
  --push-endpoint=$URL/no-such-path \
  --min-retry-delay=10s \
  --dead-letter-topic=$DEAD_TOPIC \
  --max-delivery-attempts=5                                       # 항상 404를 받는 push 구독을 만든다
gcloud pubsub subscriptions add-iam-policy-binding wm-dead-test-push \
  --member=serviceAccount:$PUBSUB_AGENT \
  --role=roles/pubsub.subscriber                                  # Pub/Sub이 옮긴 메시지를 이 구독에서 지울 수 있게 한다
gcloud pubsub topics publish wm-dead-test --message=dead-letter-test   # 메시지를 하나 넣는다
sleep 180                                                         # 다섯 번쯤 실패할 때까지 기다린다
gcloud pubsub subscriptions pull $DEAD_TOPIC-sub --limit=5 --auto-ack   # dead-letter 구독에 그 메시지가 와 있는지 본다
gcloud pubsub subscriptions delete wm-dead-test-push              # 실험용 구독을 지운다
gcloud pubsub topics delete wm-dead-test                          # 실험용 토픽을 지운다
```

### 9-8. (선택) 서비스를 둘로 나누기

지금은 한 서비스가 바깥 요청과 push를 다 받습니다. 그래서 서비스 계정 하나가 "올릴 권한"과 "읽을 권한"을 함께 갖고, 서비스를 공개하면 push 주소도 인터넷에 드러납니다.
같은 이미지를 `WM_ROLE`만 달리해 두 번 띄우면 나눌 수 있습니다.

| | `watermark-api` (`WM_ROLE=api`) | `watermark-worker` (`WM_ROLE=worker`) |
|---|---|---|
| 받는 경로 | 삽입, 검출, 업로드 주소, 조회 | push, `/health` |
| 공개 여부 | 공개 | 비공개. push용 계정에만 `run.invoker` |
| 서비스 계정 | `wm-api`: 버킷 `objectCreator`, `datastore.user`, 자기 자신에 `serviceAccountTokenCreator`, 비밀 두 개 | `wm-worker`: 버킷 `objectViewer`, `datastore.user`, 비밀 `wm-secret-key` |
| push 설정 | 필요 없음 | `WM_PUSH_SERVICE_ACCOUNT`, `WM_PUSH_AUDIENCE`(워커의 주소), `WM_PUSH_SIGNATURE=cloud-run` |

순서는 이렇습니다.

```bash
export WORKER_SA=wm-worker@$PROJECT_ID.iam.gserviceaccount.com

gcloud iam service-accounts create wm-worker --display-name=wm-worker       # 워커 전용 서비스 계정을 만든다
gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
  --member=serviceAccount:$WORKER_SA --role=roles/storage.objectViewer      # 워커는 버킷을 읽기만 한다
gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member=serviceAccount:$WORKER_SA --role=roles/datastore.user            # 작업 문서를 읽고 쓴다
gcloud secrets add-iam-policy-binding wm-secret-key \
  --member=serviceAccount:$WORKER_SA --role=roles/secretmanager.secretAccessor   # 검출에 쓸 비밀키를 읽는다

gcloud run deploy watermark-worker \
  --image=$IMAGE_V3 --region=$REGION \
  --service-account=$WORKER_SA \
  --no-allow-unauthenticated \
  --memory=1Gi --cpu=1 --concurrency=1 --max-instances=2 --timeout=60 \
  --update-secrets=WM_SECRET_KEY=wm-secret-key:1 \
  --update-env-vars=WM_ROLE=worker,WM_UPLOAD_BUCKET=$BUCKET,GOOGLE_CLOUD_PROJECT=$PROJECT_ID   # 워커를 비공개로 띄운다

export WORKER_URL=$(gcloud run services describe watermark-worker --region=$REGION --format='value(status.url)')   # 워커의 주소를 가져온다

gcloud run services update watermark-worker --region=$REGION \
  --update-env-vars=WM_PUSH_SERVICE_ACCOUNT=$PUSH_SA,WM_PUSH_AUDIENCE=$WORKER_URL,WM_PUSH_SIGNATURE=cloud-run   # 주소가 정해진 뒤 push 검증 설정을 넣는다

gcloud run services add-iam-policy-binding watermark-worker --region=$REGION \
  --member=serviceAccount:$PUSH_SA --role=roles/run.invoker                 # push용 계정만 워커를 부를 수 있게 한다

gcloud pubsub subscriptions update $SUBSCRIPTION \
  --push-endpoint=$WORKER_URL/internal/pubsub/push \
  --push-auth-service-account=$PUSH_SA \
  --push-auth-token-audience=$WORKER_URL                                    # 알림이 워커로 가게 구독을 바꾼다

gcloud run services update $SERVICE --region=$REGION \
  --update-env-vars=WM_ROLE=api \
  --remove-env-vars=WM_PUSH_SERVICE_ACCOUNT,WM_PUSH_AUDIENCE                # 원래 서비스는 바깥 요청만 받게 한다

gcloud storage buckets remove-iam-policy-binding gs://$BUCKET \
  --member=serviceAccount:$RUNTIME_SA --role=roles/storage.objectViewer     # API 쪽 계정에서 읽을 권한을 거둔다
```

워커를 처음 띄울 때 push 설정이 없어도 뜹니다. 그동안 push는 503으로 닫혀 있습니다.
이 절의 명령은 실행해 보지 못했습니다. `WM_ROLE`에 따라 경로가 나뉘는 것은 자동 테스트로 확인했습니다.

### 9-9. 키 바꾸기

**삽입용 API 키.** 새 버전을 넣고, 그 버전으로 다시 배포합니다.

```bash
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add wm-embed-api-key --data-file=-   # 새 키를 2번 버전으로 넣는다
gcloud run services update $SERVICE --region=$REGION \
  --update-secrets=WM_EMBED_API_KEY=wm-embed-api-key:2                                           # 새 버전을 쓰는 리비전을 띄운다
gcloud secrets versions disable 1 --secret=wm-embed-api-key                                      # 옛 키를 못 쓰게 한다
```

**워터마크 비밀키.** 같은 방법으로 바꿀 수 있지만, 바꾸는 순간 이전 키로 넣은 워터마크는 검출되지 않습니다.
이전 키로도 함께 검출하는 기능은 넣지 않았습니다(9-13). 키가 새어 나갔을 때만 바꿉니다.

### 9-10. 비용이 생기는 지점

| 리소스 | 무료 한도 | 실습에서 |
|---|---|---|
| Secret Manager | 월 활성 버전 6개, 읽기 1만 번 (가격 페이지, 2026년 10월 25일에 저장된 사본으로 확인) | 비밀 2개에 버전 1~2개씩. 읽기는 인스턴스가 뜰 때마다 2번 |
| Firestore | 8-6과 같은 한도를 함께 쓴다 | 업로드 주소 하나에 읽기 1번, 쓰기 1번이 더해진다 |
| Cloud Logging, Monitoring | 이 문서를 쓰면서 한도를 확인하지 못했다. 가격 페이지를 본다 | 로그는 요청 수에 비례한다. 알림 정책 3개, 지표 1개 |
| 가동 확인 | 위와 같다 | 켜면 15분마다 여러 지역에서 요청이 와 인스턴스를 깨운다 |

서비스가 공개돼 있는 동안 요금의 상한은 세 가지가 함께 정합니다. `--max-instances=2`, 업로드 주소의 하루 상한, 4-3의 예산 알림입니다.
예산 알림은 알려 주기만 하고 멈추지는 않습니다.

### 9-11. 정리

3단계에서 만든 것만 지우는 명령입니다.

```bash
gcloud monitoring policies list --format='value(name,displayName)'     # 알림 정책의 이름을 본다
gcloud monitoring policies delete <정책 이름>                            # 정책을 하나씩 지운다
gcloud monitoring uptime list-configs --format='value(name,displayName)'   # 가동 확인의 이름을 본다
gcloud monitoring uptime delete <가동 확인 이름>                         # 가동 확인을 지운다
gcloud logging metrics delete wm_denied                                 # 로그 기반 지표를 지운다
gcloud secrets delete wm-embed-api-key                                  # 삽입용 API 키를 지운다
```

`wm-secret-key`는 서비스가 쓰고 있으므로 서비스를 지운 뒤에 지웁니다(`gcloud secrets delete wm-secret-key`).
9-8을 했다면 `gcloud run services delete watermark-worker --region=$REGION`과 `gcloud iam service-accounts delete $WORKER_SA`도 실행합니다.

### 9-12. 확인한 것과 못 한 것

2026년 12월 17일, 리눅스 컨테이너(파이썬 3.13)에서 확인했습니다.

**직접 돌려 확인한 것**

- 자동 테스트 186개 통과. 2단계까지의 85개는 그대로 통과합니다. 에뮬레이터 없이 돌리면 173개 통과에 13개 건너뜀입니다.
- push 토큰 검증: 테스트 안에서 만든 임시 키로 진짜 JWT를 서명해 검증 코드를 그대로 돌렸습니다. 올바른 토큰은 통과하고, 토큰 없음, 위조 서명, 다른 수신자, 만료, 다른 계정, 확인 안 된 이메일, 다른 발급자는 거절합니다. 인증서를 한 시간 동안 다시 받지 않는 것, 키가 바뀌면 다시 받는 것, 서명이 지워진 토큰을 `cloud-run` 설정에서만 받는 것도 테스트했습니다.
- 삽입 API 키, 분당 호출 제한, 하루 상한, 역할 나누기(`WM_ROLE`), 설정이 잘못됐을 때 뜨지 않는 것: 자동 테스트로 확인.
- 하루 상한의 Firestore 구현을 Firestore 에뮬레이터에 붙여 확인.
- 전체 흐름: 에뮬레이터 세 개를 띄우고 `WM_EMBED_API_KEY`를 건 서버에서 `upload_flow_test.py` 통과(파이썬 3.11로 실행). `smoke_test.sh`는 키를 실으면 통과하고, 키 없이는 삽입에서 401로 멈춥니다.
- `security_check.py --rate-limit`: 키 없는 삽입과 틀린 키는 401, 올바른 키는 200, 계속 부르면 429와 `Retry-After`. 하루 상한을 5로 낮추고 주소를 여섯 번째로 요청하니 429.
- `K_SERVICE`를 넣어 Cloud Run인 것처럼 띄우기: 개발용 키로는 뜨지 않고, 키만 주면 삽입과 push가 503으로 닫힌 채 뜨고, 로그가 JSON 한 줄씩 나오며 요청 추적 값이 붙습니다.
- 컨테이너: 이미지를 빌드해 메모리 1GB·CPU 1개로 띄우고 `smoke_test.sh`와 `security_check.py` 통과. 개발용 키로는 컨테이너가 뜨지 않는 것도 확인.

**못 한 것**

- 실제 GCP. 9-5, 9-7, 9-8의 `gcloud` 명령은 실행해 보지 못했습니다. 명령과 옵션 이름은 gcloud 570.0.0의 도움말과 대조했습니다.
- 실제 Pub/Sub이 보내는 토큰으로 push 검증이 통과하는지. 수신자(`aud`) 값이 구독에 적힌 것과 글자 하나까지 같아야 하므로 9-6의 `upload_flow_test.py`로 꼭 확인해야 합니다.
- 비공개 서비스에서 push 토큰의 서명이 정말 지워져 오는지. 문서(9-14)는 사용자 토큰을 예로 들고 있어서, push 토큰도 그런지는 실제로 봐야 압니다. 9-5 ⑤에 두 경우의 설정을 모두 적었습니다.
- 환경 변수 `WM_SECRET_KEY`를 같은 이름의 비밀로 한 번에 바꾸는 9-5 ④의 명령. 안 되면 바로 아래 적어 둔 두 번에 나눠 하는 방법을 씁니다.
- `deploy/alert-*.json`을 Cloud Monitoring이 그대로 받아 주는지. 형식은 문서(9-14)와 대조했습니다.
- Cloud Run이 `X-Forwarded-For` 맨 뒤에 실제 접속 주소를 붙이는지. 공식 문서에서 찾지 못해 포럼 글(9-14)을 따랐습니다. 9-6의 `--rate-limit`이 429를 받으면 맞는 것입니다.
- 8장에서 확인하지 못한 채 남은 세 가지(크기 제한, 같은 주소 덮어쓰기 차단, dead-letter 이동). 앞의 둘은 9-6의 `security_check.py --storage`로, dead-letter는 9-7의 실험으로 실제 프로젝트에서 확인할 수 있게 해 두었습니다.

### 9-13. 알려진 한계

- 분당 호출 제한은 인스턴스마다 따로 세고, 여러 주소에서 나눠 보내는 것은 막지 못합니다. 제대로 막으려면 부하 분산기와 Cloud Armor를 앞에 둬야 하는데, 부하 분산기에 고정 요금이 붙어 실습에는 넣지 않았습니다.
- 검출(`/v1/detect`)은 키 없이 열려 있습니다. 검출을 많이 불러 보며 워터마크를 지우는 방법을 찾는 공격(4단계 소재)에는 호출 제한만 걸려 있습니다.
- 삽입용 API 키는 하나를 모두가 같이 씁니다. 누가 삽입했는지 구분하지 못하고, 키를 바꾸면 모두 바꿔야 합니다.
- 작업 ID를 아는 사람은 결과를 볼 수 있습니다. 사용자별 권한 확인은 여전히 없습니다.
- 워터마크 비밀키를 바꾸면 이전 키로 넣은 워터마크는 검출되지 않습니다. 이전 키로도 함께 검출하는 기능은 없습니다.
- 서비스를 나누지 않으면(9-8) 계정 하나가 올릴 권한과 읽을 권한을 함께 갖습니다.
- 인스턴스가 꽉 차서 push가 429를 받은 것도 전달 실패로 세는 점, 주소만 받고 올리지 않은 작업이 `pending`으로 남는 점, 브라우저에서 직접 올리려면 버킷에 CORS 설정이 필요한 점은 2단계와 같습니다.
- 자동 테스트를 저장소에서 돌려 주는 CI는 넣지 않았습니다.
- `/docs`와 `/openapi.json`은 공개 서비스에서 누구나 볼 수 있습니다. 경로 목록이 드러나는 것뿐이지만, 감추려면 `FastAPI(docs_url=None)`으로 끕니다.

### 9-14. 참고

- push 구독의 인증과 토큰에서 확인할 항목
  https://docs.cloud.google.com/pubsub/docs/authenticate-push-subscriptions
- 비공개 서비스에서 토큰의 서명이 지워져 오는 것 ("Identity token signature redacted by Google")
  https://docs.cloud.google.com/run/docs/troubleshooting
- Secret Manager 가격
  https://cloud.google.com/secret-manager/pricing
- 알림 정책 파일의 형식
  https://cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.alertPolicies
- `X-Forwarded-For`의 맨 뒤 값에 대한 포럼 글 (공식 문서가 아님)
  https://discuss.google.dev/t/cloud-run-which-client-ip-can-i-safely-use-for-rate-limiting/409611
