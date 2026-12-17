# 워터마크 검출 실습

이미지에 보이지 않는 워터마크를 넣고, 올라온 이미지에 그 워터마크가 있는지 판정하는 작은 서비스입니다. 이미지에 붙은 C2PA 정보(콘텐츠 자격 증명)의 서명도 함께 검증합니다. API 서버와, 그 위에 얹은 사용자 화면으로 이뤄져 있습니다.
Google Cloud 위에 단계별로 붙여 나갑니다.

- 1단계(1~7장): 검출 API를 만들어 로컬에서 돌려 보고, 컨테이너로 Cloud Run에 올립니다.
- 2단계(8장): 파일을 Cloud Storage에 직접 올리고, Pub/Sub으로 검출을 넘기고, 결과를 Firestore에 저장합니다.
- 3단계(9장): 서비스를 공개해도 버티도록 앱에 잠금(API 키, push 토큰 검증, 호출 제한, Secret Manager)을 넣고, 로그와 알림을 붙입니다.
- 4단계(10장): 서비스의 첫 주소에 사용자가 쓰는 화면을 붙입니다. 이미지를 끌어다 놓으면 결과를 사람이 읽는 말로 보여 줍니다.
- 5단계(11장): 올라온 이미지의 C2PA 정보를 읽고 서명을 검증해, 워터마크 결과 옆에 함께 보여 줍니다.
- 6단계(12장): 워터마크를 넣는 화면(`/embed`)을 붙입니다. 이미지와 숫자를 넣으면 워터마크가 든 PNG를 내려받습니다. 삽입은 키 없이 누구나 쓸 수 있게 열고, 대신 삽입과 업로드에 하루 10건씩 상한을 둡니다.
- 7단계(공격 실험)는 이 위에 이어서 붙입니다.
- 텍스트 워터마크는 넣지 않았습니다. 공개 도구(MarkLLM 등)는 언어 모델을 함께 띄워야 해서 CPU 컨테이너에는 무겁습니다. GPU를 켜는 공격 실험 단계에서 다루는 편이 맞습니다.

## 단계와 태그

각 단계가 끝난 커밋에 `stage-N` 태그를 답니다. 태그 목록만 보면 어디까지 진행됐는지 알 수 있습니다.

| 태그 | 단계 |
|---|---|
| `stage-1` | 검출 API |
| `stage-2` | 업로드 흐름 |
| `stage-3` | 보안과 운영 |
| `stage-4` | 사용자 화면 |
| `stage-5` | C2PA 검증 |
| `stage-6` | 워터마크 넣기 화면 |
| `stage-7` | 공격 실험 (예정) |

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
│   ├── limits.py      3단계: 주소별 호출 제한, 하루 상한 규칙 (6단계: 삽입의 하루 상한을 세는 메모리 계수기)
│   ├── logs.py        3단계: Cloud Logging용 JSON 로그
│   ├── site.py        4단계: 화면과 그 파일 내주기, 보안 헤더, 화면용 설정
│   ├── c2pa_check.py  5단계: C2PA 기록 읽기와 서명 검증
│   ├── provenance.py  5단계: 검증기가 없거나 실패해도 검출 결과가 나가게 하는 층
│   ├── c2pa_trust/    5단계: C2PA 신뢰 목록 (받아 온 인증서 목록과 그 출처)
│   └── static/        4단계: 사용자 화면 (index.html, app.css, app.js, logic.mjs, favicon.svg)
│                      6단계: 워터마크 넣기 화면 (embed.html, embed.css, embed.js, embed-logic.mjs)
├── tests/             자동 테스트 293개 (그중 13개는 에뮬레이터가 떠 있을 때만 돈다)
│   └── js/            4~6단계: 화면 동작 테스트 57개 (node로 돈다. pytest가 함께 돌려 준다)
├── scripts/
│   ├── smoke_test.sh        떠 있는 서버에 실제 요청을 보내 1단계 API 확인
│   ├── upload_flow_test.py  떠 있는 서버에 실제 요청을 보내 2단계 흐름 확인
│   ├── security_check.py    떠 있는 서버에 실제 요청을 보내 3단계 잠금과 6단계 삽입 설정 확인
│   ├── c2pa_check.py        떠 있는 서버에 실제 요청을 보내 5단계 C2PA 검증 확인
│   └── local_emulators.sh   로컬 에뮬레이터에 버킷, 토픽, 구독 만들기
├── deploy/bucket-lifecycle.json   버킷의 자동 삭제 규칙
├── deploy/alert-*.json            3단계: 알림 정책 세 개 (5xx, dead-letter, 거절된 요청)
├── deploy/bucket-cors.json        4단계: 브라우저가 버킷에 직접 올릴 수 있게 하는 설정
├── docker-compose.yml      로컬 에뮬레이터 (Firestore, Pub/Sub, Cloud Storage)
├── samples/sample.jpg      시험용 이미지 (난수로 만든 그림. 만든 도구가 붙인 C2PA 기록이 들어 있다. 11-6)
├── Dockerfile
├── requirements.txt        실행용 패키지
└── requirements-dev.txt    테스트용 패키지
```

| 경로 | 하는 일 |
|---|---|
| `GET /` | (4단계) 사용자 화면. 이미지를 올리고 결과를 본다 |
| `GET /embed` | (6단계) 워터마크 넣기 화면. 이미지와 숫자를 넣고 워터마크가 든 PNG를 받는다 |
| `GET /health` | 서버가 살아 있는지 확인 |
| `POST /v1/embed` | 이미지(`image`)와 숫자(`message`, 0~65535)를 받아 워터마크가 든 PNG를 돌려줌. 3단계부터 `X-API-Key` 필요. 6단계부터는 서버에 삽입용 키를 설정했을 때만 필요하고, 하루 상한(기본 10건)이 걸린다 |
| `POST /v1/detect` | 이미지(`image`)를 받아 워터마크 유무를 JSON으로 돌려줌. 5단계부터 C2PA 검증 결과(`c2pa`)도 함께 |
| `GET /docs` | 브라우저에서 직접 눌러 볼 수 있는 API 문서 (개발자용) |
| `POST /v1/uploads` | (2단계) 작업을 만들고 파일을 올릴 주소를 돌려줌. 3단계부터 하루 상한이 걸린다(6단계부터 기본 10건) |
| `GET /v1/jobs/{job_id}` | (2단계) 작업 상태와 검출 결과를 돌려줌. 5단계부터 C2PA 검증 결과도 함께 |
| `POST /internal/pubsub/push` | (2단계) Pub/Sub이 "파일이 올라왔다"는 알림을 전달하는 곳. 3단계부터 앱이 토큰을 검증 |
| `GET /v1/site-config` | (4단계) 화면이 알아야 하는 한도(형식, 용량, 업로드 흐름이 켜져 있는지). 6단계부터 삽입에 키가 필요한지와 삽입의 하루 상한도 알려 준다 |
| `GET /static/…` | (4단계) 화면이 쓰는 파일 |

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

2단계 설정은 8-2에, 3단계 설정(API 키, push 검증, 호출 제한 등)은 9-3에, C2PA 검증을 끄는 `WM_C2PA`는 11-5에 있습니다.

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
bash scripts/smoke_test.sh http://localhost:8080   # 상태 확인 → 삽입 → 검출 → 원본 검출 → 화면을 차례로 확인한다
```

직접 요청을 보내려면 이렇게 합니다.

```bash
curl -F "image=@samples/sample.jpg" -F "message=1234" -o marked.png http://localhost:8080/v1/embed   # 워터마크 삽입
curl -F "image=@marked.png" http://localhost:8080/v1/detect           # 검출됨이 나와야 함
curl -F "image=@samples/sample.jpg" http://localhost:8080/v1/detect   # 검출 안 됨이 나와야 함
```

브라우저에서 `http://localhost:8080/`을 열면 사용자 화면이 나옵니다(4단계, 10장). 위에서 만든 `marked.png`를 끌어다 놓으면 검출됐다고 나옵니다.
`http://localhost:8080/docs`에는 개발자용 API 문서가 그대로 있습니다.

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

7단계 공격 실험의 출발점이 됩니다.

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
python -m pytest                                            # 위 환경 변수가 있으면 건너뛰던 13개까지 211개가 모두 돈다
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
- 브라우저에서 직접 올리려면 버킷에 CORS 설정이 필요합니다. 지금은 스크립트와 `curl`로만 올립니다. → 4단계에서 화면과 함께 넣음(10-3, 10-6).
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

**6단계에서 달라진 점.** 세 가지가 바뀌었습니다. 삽입의 API 키는 선택 사항이 됐습니다(설정하지 않으면 Cloud Run 위에서도 503으로 닫지 않고 누구나 넣을 수 있습니다). 삽입에 하루 상한이 생겼습니다(기본 10건). 업로드 주소의 하루 상한 기본값이 500에서 10으로 줄었습니다.
이 장은 3단계 때의 모습대로 두고, 값이 달라진 곳에만 "6단계부터"라고 적었습니다. 바꾼 이유와 자세한 동작은 12-1과 12-3에 있습니다.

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
| `WM_EMBED_API_KEY` | 삽입이 열려 있고 경고 | 삽입이 503 (6단계부터는 Cloud Run 위에서도 열려 있다. 12-1) |
| `WM_PUSH_SERVICE_ACCOUNT`, `WM_PUSH_AUDIENCE` | push가 열려 있음(에뮬레이터는 토큰을 붙이지 않는다) | push가 503 |

### 9-2. 달라진 동작

| 경로 | 달라진 점 |
|---|---|
| `POST /v1/embed` | `X-API-Key` 헤더가 필요. 없거나 틀리면 401 (6단계부터는 서버에 키를 설정했을 때만. 12-3) |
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
- 업로드 주소의 하루 상한. 모든 주소를 합쳐 하루(UTC) 500개입니다(6단계부터 기본값은 10개. 12-3). Firestore 문서 `usage/uploads-<날짜>`에 트랜잭션으로 셉니다.

분당 제한은 인스턴스의 메모리에 셉니다. 인스턴스가 둘이면 최대 두 배까지 통과하고, 인스턴스가 새로 뜨면 0부터 다시 셉니다. 정확한 한도가 아니라 한 주소가 쏟아붓는 것을 막는 장치입니다.
여러 주소에서 나눠 보내는 것은 이 제한으로 막지 못합니다. 그쪽의 상한은 하루 상한과 `--max-instances=2`, 예산 알림입니다.

클라이언트 주소는 `X-Forwarded-For` 헤더의 맨 뒤 값으로 봅니다. 앞쪽 값은 보내는 사람이 마음대로 써넣을 수 있고, 맨 뒤는 Cloud Run의 프록시가 붙입니다.
이 동작은 공식 문서가 아니라 Google 개발자 포럼의 글로 확인한 것이라, 9-6에서 실제 로그의 `client_ip`가 내 주소로 찍히는지 한 번 봐야 합니다. 앞에 부하 분산기를 두면 `WM_TRUSTED_PROXY_HOPS`를 그 수만큼 늘립니다.

### 9-3. 설정 (환경 변수)

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `WM_EMBED_API_KEY` | 없음 | 삽입에 필요한 API 키. Secret Manager에서 넘긴다. 6단계부터는 비워 두면 키 없이 누구나 넣을 수 있다(12-1) |
| `WM_PUSH_SERVICE_ACCOUNT` | 없음 | push 토큰에 적혀 있어야 하는 서비스 계정. 구독의 `--push-auth-service-account` 값 |
| `WM_PUSH_AUDIENCE` | 없음 | push 토큰에 적혀 있어야 하는 수신자. 구독의 `--push-auth-token-audience` 값. 위 값과 둘 다 주거나 둘 다 비운다 |
| `WM_PUSH_SIGNATURE` | `verify` | `verify`는 앱이 서명을 검증한다. `cloud-run`은 비공개 서비스에서 Cloud Run이 지우고 넘긴 서명을 믿는다(9-5 ⑤) |
| `WM_RATE_LIMIT_PER_MINUTE` | `30` | 한 주소가 1분에 보낼 수 있는 삽입·검출·업로드 시작 요청 수. 0이면 제한 없음 |
| `WM_READ_RATE_LIMIT_PER_MINUTE` | `120` | 한 주소가 1분에 보낼 수 있는 결과 조회 수. 0이면 제한 없음 |
| `WM_DAILY_UPLOAD_LIMIT` | `10` (5단계까지 `500`) | 하루(UTC)에 발급하는 업로드 주소의 전체 상한. 0이면 제한 없음 |
| `WM_DAILY_EMBED_LIMIT` | `10` | (6단계) 하루(UTC)에 넣어 주는 워터마크의 전체 상한. 0이면 제한 없음. 12-3 |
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
K_SERVICE=local WM_SECRET_KEY=some-key uvicorn app.main:app --port 8080    # 뜨지만 삽입은 503 (API 키가 없어서. 6단계부터는 503 대신 키 없이 열린다)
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

openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets create wm-embed-api-key \
  --replication-policy=automatic --data-file=-          # 삽입용 API 키를 새로 만들어 비밀 "wm-embed-api-key"에 넣는다
```

`WM_SECRET_KEY` 변수에는 4-7에서 만든 값이 들어 있어야 합니다. 다른 값을 넣으면 지금까지 넣은 워터마크가 검출되지 않습니다.
값을 잃어버렸다면 서비스 설정에서 볼 수 있습니다.

```bash
gcloud run services describe $SERVICE --region=$REGION --format=yaml | grep -A1 WM_SECRET_KEY   # 지금 환경 변수로 들어 있는 값을 본다
```

`printf %s`와 `tr -d '\r\n'`은 값 끝에 줄바꿈이 붙지 않게 합니다. 줄바꿈이 붙으면 그것까지 키의 일부가 됩니다.
Windows의 `openssl`은 줄 끝에 `\r`(캐리지 리턴)까지 붙여서, `\n`만 지우면 `\r`이 키에 남습니다. 그래서 둘 다 지웁니다.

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
| 삽입이 503 | `WM_EMBED_API_KEY`가 없다. ④ (5단계까지의 이미지에서만. 6단계부터는 키가 없으면 열린다) |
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
| `embed_quota_exhausted` | WARNING | (6단계) 삽입의 하루 상한을 다 씀 |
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
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add wm-embed-api-key --data-file=-   # 새 키를 2번 버전으로 넣는다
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
6단계부터는 삽입도 키 없이 열려 있어서 삽입의 하루 상한이 여기에 더해집니다(12-8).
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
- 검출(`/v1/detect`)은 키 없이 열려 있습니다. 검출을 많이 불러 보며 워터마크를 지우는 방법을 찾는 공격(7단계 소재)에는 호출 제한만 걸려 있습니다.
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

## 10. 4단계: 사용자 화면

3단계까지는 서비스 주소를 열어 볼 수 있는 것이 개발자용 API 문서(`/docs`, Swagger UI)뿐이었습니다.
4단계는 서비스의 첫 주소(`/`)에 사용자가 쓰는 화면을 붙입니다. 이미지를 끌어다 놓으면 확인이 진행되고, 결과를 사람이 읽는 말로 보여 줍니다.
검출 로직과 API는 그대로입니다. 그 위에 화면을 얹었습니다.

| | 넣은 것 | 어디에 |
|---|---|---|
| 화면 | 파일 고르기, 확인 중, 결과, 확인하지 못함의 네 모습. 결과 예시와 자주 묻는 질문 | `app/static/index.html`, `app.css` |
| 화면 | 누르고 끌어다 놓는 일을 받는 코드와, 서버와 주고받는 논리를 나눔 | `app/static/app.js`, `logic.mjs` |
| 서버 | `/`와 `/static/…`으로 화면을 내주고, `/v1/site-config`로 한도를 알려 줌 | `app/site.py` |
| 보안 | 화면 응답에 보안 헤더(CSP 등) | `app/site.py`, 10-4 |
| GCP | 브라우저가 버킷에 직접 올릴 수 있게 하는 버킷 CORS 설정 | `deploy/bucket-cors.json`, 10-6 |
| 테스트 | 브라우저 없이 화면의 동작을 확인하는 테스트 | `tests/js/`, `tests/test_site.py` |

화면을 만드는 데 따로 설치하거나 빌드하는 것은 없습니다. HTML, CSS, 자바스크립트 파일을 그대로 내줍니다.
공개된 워터마크 검출 사이트들이 공통으로 쓰는 흐름(안내 → 올리기 → 확인 중 → 결과 → 예시 → 자주 묻는 질문)을 따랐고, 이름과 문구와 모양은 새로 만들었습니다.
넣지 않은 것은 10-12에 적었습니다.

### 10-1. 화면의 흐름

화면은 네 가지 모습 가운데 하나만 보여 줍니다.

```
① 파일 고르기 ──(끌어다 놓기, 파일 선택, 붙여 넣기)──▶ ② 확인 중 ──▶ ③ 결과 ──(다른 이미지 확인)──▶ ①
   │                                                     │
   │ 형식이나 용량이 맞지 않으면                           ├─(취소)──▶ ①
   │ 올리지 않고 그 자리에서 안내                          └─(실패)──▶ ④ 확인하지 못함 ──(다시 시도)──▶ ②
   │
   └─(예시 보기)──▶ ③ 결과 (예시라고 표시. 서버를 부르지 않는다)
```

결과 화면에는 위에서부터 이런 것이 나옵니다.

| 부분 | 내용 |
|---|---|
| 판정 | "워터마크가 검출되었습니다" 또는 "워터마크를 찾지 못했습니다"와 한두 문장의 설명 |
| 파일 한 줄 | 미리 보기, 파일 이름, `PNG · 1.2MB · 640 × 480` |
| 막대 | 서명 48비트 가운데 몇 비트가 맞았는지. 세로선이 검출 기준(41비트)이다 |
| 자세한 결과 | 일치한 서명 비트, 검출 기준, 우연히 이만큼 맞을 확률, 담긴 숫자(검출됐을 때만), 이미지 크기, 검출 방식, 처리 경로 |

문구에서 조심한 것이 두 가지 있습니다.

- 찾지 못한 결과를 "워터마크가 없습니다"라고 쓰지 않았습니다. 크기를 바꾸거나 자르거나 돌린 이미지는 워터마크가 있어도 읽지 못하기 때문입니다(6장).
- 서명이 48비트 다 맞지 않았는데 검출로 판정된 경우에는, 담긴 숫자에도 틀린 비트가 있을 수 있다고 덧붙입니다.

### 10-2. 달라진 동작

| 경로 | 달라진 점 |
|---|---|
| `GET /` | 새로 생김. 사용자 화면을 돌려준다. 전에는 404였다 |
| `GET /static/…` | 새로 생김. 화면이 쓰는 파일 다섯 개(합쳐서 약 45KB) |
| `GET /v1/site-config` | 새로 생김. 화면이 알아야 하는 한도. 읽기 호출 제한(분당 120번)에 함께 센다 |
| `GET /docs` | 그대로. 화면 위쪽의 "API 문서"가 여기로 간다 |
| 그 밖의 API | 그대로 |

`/v1/site-config`는 이런 값을 돌려줍니다. 누구나 볼 수 있는 응답이라 키나 버킷 이름은 넣지 않았습니다.

```json
{"upload_flow": true, "max_upload_bytes": 10485760, "max_pixels": 4194304, "min_side": 128,
 "content_types": ["image/png", "image/jpeg", "image/webp"], "job_retention_days": 7}
```

화면은 이 값으로 안내 문구(받는 형식, 최대 용량)를 채우고, 형식이 다르거나 너무 큰 파일은 올리기 전에 걸러 냅니다. 같은 검사는 서버가 다시 합니다.
이 응답을 받지 못해도 화면은 서버의 기본값과 같은 값으로 동작합니다.

`WM_ROLE=worker`로 띄운 서비스(9-8)에는 화면이 없습니다. 화면은 바깥에서 부르는 역할(`all`, `api`)에만 붙습니다.

확인 화면(`/`)은 삽입(`/v1/embed`)을 부르지 않습니다. 삽입에는 API 키가 필요한데, 화면이 알아서 삽입을 부르려면 그 키를 화면 파일에 실어야 하기 때문입니다.
6단계에서 워터마크 넣기 화면(`/embed`)이 따로 생겼습니다. 그 화면도 키를 파일에 싣지 않고, 쓰는 사람이 직접 넣게 합니다(12장).
화면 파일과 `/v1/site-config`, `/openapi.json`에 비밀키와 API 키가 들어 있지 않다는 것은 테스트(`tests/test_site.py`)가 확인합니다.

### 10-3. 화면이 검사를 맡기는 두 가지 길

화면은 `/v1/site-config`의 `upload_flow`를 보고 길을 고릅니다.

```
업로드 흐름이 켜져 있을 때 (WM_UPLOAD_BUCKET이 있을 때. 8장의 흐름을 브라우저가 그대로 밟는다)

브라우저 ──① POST /v1/uploads──────────────▶ API        작업 ID와 올릴 주소를 받는다
브라우저 ──② PUT (받은 주소, 받은 헤더 그대로)──▶ 버킷       파일은 API를 거치지 않고 버킷으로 간다
브라우저 ──③ GET /v1/jobs/{id} (되풀이)──────▶ API        done이나 failed가 될 때까지 조회한다

업로드 흐름이 꺼져 있을 때 (로컬에서 uvicorn만 띄웠을 때)

브라우저 ──POST /v1/detect (파일을 실어서)────▶ API        그 자리에서 결과를 받는다
```

③의 조회는 0.5초 뒤에 시작해 간격을 1.5배씩 늘리고 3초를 넘기지 않습니다. 60초가 지나도 결과가 없으면 그만 기다리고 다시 시도하라고 안내합니다.
조회가 호출 제한(429)에 걸리면 서버가 알려 준 시간(`Retry-After`)만큼 쉬었다가 이어서 기다립니다.

**버킷에 CORS 설정이 필요한 이유.** 화면은 서비스 주소(`https://…run.app`)에서 왔는데, ②의 요청은 다른 주소(`https://storage.googleapis.com`)로 갑니다.
브라우저는 이렇게 다른 곳으로 가는 요청을 그냥 보내지 않습니다. 먼저 그 서버에 "이 사이트에서 온 PUT 요청을, 이런 헤더를 붙여 보내도 되느냐"고 묻고(사전 요청, `OPTIONS`), 된다는 답이 와야 진짜 요청을 보냅니다.
이것이 CORS입니다. `curl`이나 스크립트는 이 확인을 하지 않기 때문에 2단계와 3단계에서는 필요가 없었습니다.

버킷이 그 물음에 답하게 하는 설정이 `deploy/bucket-cors.json`입니다.

```json
[{"origin": ["https://SERVICE_URL"], "method": ["PUT"],
  "responseHeader": ["Content-Type", "x-goog-content-length-range"], "maxAgeSeconds": 3600}]
```

| 항목 | 뜻 |
|---|---|
| `origin` | 요청을 보내도 되는 사이트. 브라우저 주소창의 주소와 글자 그대로 같아야 한다(`https://`부터 도메인까지, 끝에 `/` 없이). `SERVICE_URL`은 자리 표시이고 10-6에서 실제 주소로 바꾼다 |
| `method` | 허용하는 요청 종류. 올리기(`PUT`)만 연다. 화면은 버킷에서 아무것도 읽지 않는다 |
| `responseHeader` | 사전 요청에서 허용할 헤더. 서버가 "이 헤더를 붙여 올려라"고 알려 주는 두 개다(8-2의 `upload.headers`). 하나라도 빠지면 브라우저가 막는다 |
| `maxAgeSeconds` | 브라우저가 이 답을 기억해 두는 시간. 그동안은 사전 요청을 다시 하지 않는다 |

CORS는 "어느 사이트의 화면이 이 버킷으로 요청을 보낼 수 있는가"만 정합니다. 버킷의 권한을 여는 것이 아닙니다.
올리려면 여전히 서명된 주소가 있어야 하고, 크기 제한과 덮어쓰기 차단(8장, 9장)도 그대로입니다.
`deploy/bucket-cors.json`의 허용 목록이 서버가 알려 주는 헤더와 어긋나지 않는지는 테스트가 확인합니다.

**CORS가 막혔을 때.** 버킷으로 가는 요청이 응답도 받지 못하고 실패하면, 화면은 멈추지 않고 파일을 `/v1/detect`로 직접 보내 검사를 끝냅니다.
어느 길로 검사했는지는 결과 화면의 "자세한 결과 보기" 맨 아래 "처리 경로"에 나옵니다.
그래서 CORS 설정을 빠뜨려도 화면은 동작하지만, 그때는 주소만 받고 올리지 않은 작업이 `pending`으로 남고 하루 상한을 한 칸 씁니다. 10-7에서 처리 경로를 꼭 확인합니다.

### 10-4. 화면을 지키는 설정

화면(`/`)과 그 파일(`/static/…`)의 응답에는 보안 헤더가 붙습니다.

| 헤더 | 값 | 뜻 |
|---|---|---|
| `Content-Security-Policy` | 아래 표 | 화면이 무엇을 불러오고 어디로 요청을 보낼 수 있는지의 허용 목록(CSP) |
| `X-Content-Type-Options` | `nosniff` | 브라우저가 파일 형식을 제멋대로 짐작하지 않게 한다 |
| `Referrer-Policy` | `no-referrer` | 화면에서 다른 곳으로 갈 때 어디서 왔는지 알리지 않는다 |
| `X-Frame-Options` | `DENY` | 다른 사이트가 이 화면을 자기 페이지 안에 넣지 못한다(옛 브라우저용. 새 브라우저는 CSP의 `frame-ancestors`를 본다) |
| `Cache-Control` | `no-cache` | 화면 파일을 쓸 때마다 바뀌었는지 서버에 묻는다. 배포하면 바로 새 화면이 보인다 |

CSP는 "기본은 아무것도 안 됨"에서 시작해 필요한 것만 엽니다.

| 지시어 | 값 | 뜻 |
|---|---|---|
| `default-src` | `'none'` | 따로 적지 않은 것은 모두 막는다 |
| `script-src`, `style-src` | `'self'` | 이 서버에서 온 스크립트와 스타일 파일만 쓴다. 페이지 안에 직접 쓴 것(인라인)은 실행되지 않는다 |
| `img-src` | `'self' blob:` | 이 서버의 이미지와, 고른 파일의 미리 보기(`blob:`은 브라우저 안에서만 통하는 주소) |
| `connect-src` | `'self'`, 업로드 흐름이 켜져 있으면 `https://storage.googleapis.com`도 | 화면이 요청을 보낼 수 있는 곳. API와 버킷뿐이다 |
| `base-uri`, `form-action` | `'none'` | 주소 기준을 바꾸거나 폼을 다른 곳으로 보내지 못한다 |
| `frame-ancestors` | `'none'` | 다른 사이트의 페이지 안에 들어가지 않는다 |

이렇게 해 두면 누군가 페이지에 스크립트를 끼워 넣는 데 성공해도 그 스크립트는 실행되지 않고, 올린 이미지를 다른 서버로 빼돌릴 수도 없습니다.
이 정책을 지키려고 `index.html`에는 직접 쓴 스크립트, 스타일, `style` 속성, `onclick` 같은 속성, 바깥 주소의 파일이 없습니다(테스트가 확인합니다).
파일 이름이나 서버의 오류 문구처럼 바깥에서 온 글자는 화면에 글자로만 넣습니다(`textContent`). HTML로 해석되지 않습니다.

API 응답과 `/docs`에는 이 헤더를 붙이지 않았습니다. `/docs`의 Swagger UI는 바깥 CDN의 스크립트를 쓰기 때문에 같은 정책을 걸면 깨집니다.

로컬 에뮬레이터를 쓸 때는 `STORAGE_EMULATOR_HOST`(8-3)의 주소가 `connect-src`에 들어갑니다. 주소가 `http://localhost:4443` 같은 모양이 아니면 서버가 뜨지 않고 이유를 알려 줍니다.
새로 생긴 환경 변수는 없습니다.

### 10-5. 로컬에서 확인

```bash
uvicorn app.main:app --port 8080                  # 서버를 띄운다 (3장과 같다)
bash scripts/smoke_test.sh http://localhost:8080   # 다른 터미널에서. 5번째 줄에서 화면이 나오는지도 본다
```

브라우저에서 `http://localhost:8080/`을 엽니다. 3장의 `curl` 명령으로 만든 `marked.png`를 끌어다 놓으면 검출됐다고 나오고, `samples/sample.jpg`는 찾지 못했다고 나옵니다.
이때는 업로드 흐름이 꺼져 있으므로 처리 경로가 "서버로 직접 보내 검사"입니다.

업로드 흐름까지 보려면 8-3대로 에뮬레이터를 띄우고 환경 변수를 넣어 서버를 띄웁니다.
에뮬레이터를 전부터 띄워 두었다면 `docker compose up -d`를 다시 실행합니다. `docker-compose.yml`에 업로드 헤더를 허용하는 옵션(`-cors-headers`)이 더해져서 저장소 에뮬레이터가 새로 떠야 합니다.

테스트는 이렇게 돌립니다.

```bash
python -m pytest                          # 화면 테스트까지 함께 돈다. node가 깔려 있으면 자바스크립트 테스트도 돌려 준다
node --test tests/js/logic.test.mjs       # 자바스크립트 테스트만 따로 돌린다 (node 22에서 확인. 설치할 패키지는 없다)
```

`node`가 없으면 `pytest`가 자바스크립트 테스트 한 개를 건너뜁니다.

### 10-6. GCP에 적용하기

9장까지 마친 상태에서 시작합니다. 4-1과 8-4 ⓪의 변수가 설정돼 있어야 합니다.
두 가지를 합니다. 버킷에 CORS 설정을 걸고(①), 새 이미지를 배포합니다(②). 순서는 바뀌어도 됩니다.

#### ⓪ 변수

```bash
export IMAGE_V4=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v4   # 4단계 이미지의 주소
export URL=$(gcloud run services describe $SERVICE --region=$REGION \
  --format='value(status.url)' | tr -d '\r')                            # 서비스 주소. tr은 Windows에서 값 끝에 붙는 \r을 지운다
echo "[$URL]"                                                           # [https://…run.app] 꼴이어야 한다. 끝에 /나 빈칸이 없어야 한다
```

#### ① 버킷에 CORS 설정 걸기

```bash
sed "s|https://SERVICE_URL|$URL|" deploy/bucket-cors.json > bucket-cors.local.json   # 자리 표시를 실제 서비스 주소로 바꾼 사본을 만든다
cat bucket-cors.local.json                                                           # origin에 서비스 주소가 들어갔는지 본다
gcloud storage buckets update gs://$BUCKET --cors-file=bucket-cors.local.json        # 버킷에 CORS 설정을 건다
gcloud storage buckets describe gs://$BUCKET --format=json | grep -i -A12 cors       # 걸린 설정을 본다
rm bucket-cors.local.json                                                            # 사본을 지운다
```

`origin`은 브라우저 주소창에 보이는 주소와 글자 그대로 같아야 합니다.
Cloud Run 서비스는 주소가 두 가지 모양으로 나올 수 있습니다(콘솔의 서비스 화면에 함께 보입니다). 다른 쪽 주소로도 화면을 열 생각이면 `bucket-cors.local.json`의 `origin` 목록에 그 주소도 넣은 다음 겁니다.
서비스 주소가 바뀌면(서비스를 다시 만들거나 도메인을 붙이면) 이 설정도 다시 걸어야 합니다.

#### ② 새 이미지 배포

```bash
gcloud builds submit --tag=$IMAGE_V4 .                          # 4단계 코드를 빌드해 v4 태그로 저장한다
gcloud run deploy $SERVICE --image=$IMAGE_V4 --region=$REGION   # 이미지만 바꾼다
```

이미지만 지정하면 환경 변수, 비밀, 서비스 계정, 메모리 같은 나머지 설정은 그대로 남습니다. 새로 넣을 환경 변수는 없습니다.
화면 파일은 `app/static/`에 있고 `Dockerfile`이 `app` 폴더를 통째로 복사하므로 이미지에 함께 들어갑니다.

배포가 끝나면 서비스 주소(`$URL`)가 곧 화면입니다. 서비스가 비공개라면 4-8의 프록시로 엽니다.
프록시로 열면 주소창의 주소가 `http://localhost:8080`이라 버킷 CORS의 `origin`과 다릅니다. 그때는 화면이 직접 보내는 길로 검사합니다(10-3).

### 10-7. 확인

먼저 명령으로 확인합니다.

```bash
API_KEY=$API_KEY bash scripts/smoke_test.sh $URL                                     # 5번째 줄에서 "파일 올리기 화면이 나옴"이 찍혀야 한다
curl -s -o /dev/null -D - $URL/ | grep -i -E "^HTTP|content-security-policy"        # 200이고, 정책의 connect-src에 https://storage.googleapis.com이 있어야 한다
curl -s $URL/v1/site-config                                                          # "upload_flow":true 여야 한다

curl -s -o /dev/null -D - -X OPTIONS \
  -H "Origin: $URL" \
  -H "Access-Control-Request-Method: PUT" \
  -H "Access-Control-Request-Headers: content-type,x-goog-content-length-range" \
  "https://storage.googleapis.com/$BUCKET/uploads/cors-check" | grep -i access-control   # 브라우저의 사전 요청을 흉내 낸다
```

마지막 명령에서 `access-control-allow-origin: <서비스 주소>`가 찍히면 버킷이 화면의 업로드를 받아 줍니다. 아무것도 안 찍히면 ①이 걸리지 않았거나 `origin`이 다릅니다.

그다음 브라우저에서 확인합니다. 화면의 모양과 실제 브라우저에서의 동작은 이 문서를 쓰면서 확인하지 못한 부분이라(10-11), 여기서 처음 보게 됩니다.

1. `$URL`을 연다. API 문서가 아니라 올리기 화면이 나온다.
2. 워터마크를 넣은 이미지(`smoke_test.sh`가 저장했다고 알려 주는 `marked.png`)를 끌어다 놓는다. "검출되었습니다"와 담긴 숫자 1234가 나온다.
3. "자세한 결과 보기"를 열어 처리 경로가 "저장소에 올린 뒤 따로 검사 (업로드 흐름)"인지 본다. "서버로 직접 보내 검사"라면 아래 표의 첫 줄을 본다.
4. `samples/sample.jpg`를 올린다. "찾지 못했습니다"가 나온다.
5. 이미지가 아닌 파일을 끌어다 놓는다. 올리지 않고 그 자리에서 형식을 안내한다.
6. "검출된 예시 보기"와 "찾지 못한 예시 보기"를 눌러 본다. 예시라는 표시가 나온다.
7. 개발자 도구(F12)의 콘솔에 빨간 줄(CSP 위반, CORS 오류)이 없는지 본다.
8. 창을 좁혀 보고, 시스템을 다크 모드로 바꿔 본다. Tab 키만으로 파일 선택부터 결과까지 갈 수 있는지도 본다.

막히면 이렇게 좁혀 갑니다.

| 증상 | 볼 곳 |
|---|---|
| 처리 경로가 "서버로 직접 보내 검사" | 콘솔에 CORS 오류가 있으면 ①. `origin`이 주소창의 주소와 글자 그대로 같은지 본다. `/v1/site-config`의 `upload_flow`가 `false`면 `WM_UPLOAD_BUCKET`이 빠졌다(8-4 ⑤) |
| `/`가 404 | 옛 이미지가 떠 있다. `gcloud run services describe $SERVICE --region=$REGION --format='value(spec.template.spec.containers[0].image)'`로 이미지가 v4인지 본다. 9-8로 나눈 워커 서비스라면 화면이 없는 것이 정상이다 |
| 꾸밈 없이 글자만 나옴 | `$URL/static/app.css`가 200인지, 콘솔에 CSP 위반이 있는지 |
| 버튼을 눌러도 반응이 없음 | `$URL/static/app.js`와 `logic.mjs`가 200이고 `content-type`이 `text/javascript`인지, 콘솔의 오류 |
| "요청이 너무 많습니다" | 호출 제한(9-2). 조금 뒤 다시 시도한다 |
| "예상보다 오래 걸리고 있습니다" | 작업이 `pending`에 머문 것이다. 8-5와 9-6의 표에서 `pending` 줄을 본다 |
| "업로드 주소가 만료됐습니다" | 주소를 받고 10분(`WM_SIGNED_URL_TTL_SECONDS`) 넘게 지난 뒤 올린 경우다. 다시 시도하면 된다. 바로 올렸는데도 나오면 8-5의 `SignatureDoesNotMatch` 줄을 본다 |

### 10-8. 화면을 고치려면

| 파일 | 맡은 일 |
|---|---|
| `index.html` | 화면의 뼈대와 고정 문구(안내, 자주 묻는 질문) |
| `app.css` | 모양. 색은 맨 위의 변수에 모여 있고, 다크 모드용 값이 바로 아래에 있다 |
| `app.js` | 누르고 끌어다 놓는 일을 받아 화면을 바꾼다 |
| `logic.mjs` | 서버와 주고받는 순서, 오류 문구, 결과를 말로 바꾸는 일. 화면 요소를 만지지 않아서 `node`로 테스트할 수 있다 |

고칠 때 지킬 것이 세 가지 있습니다.

- 페이지 안에 스크립트나 스타일을 직접 쓰지 않습니다. CSP가 막습니다. 파일로 따로 둡니다.
- 바깥 주소의 글꼴, 이미지, 스크립트를 가져오지 않습니다. 필요하면 `app/static/`에 넣고 `connect-src`처럼 정책을 함께 고칩니다.
- 바깥에서 온 글자(파일 이름, 서버 응답)는 `textContent`로만 넣습니다.

고친 뒤에는 `python -m pytest`를 돌리고, 10-6 ②처럼 이미지를 다시 빌드해 배포합니다. 화면만 고쳤다면 버킷 설정은 건드릴 필요가 없습니다.

### 10-9. 비용이 생기는 지점

| 무엇이 | 어떻게 |
|---|---|
| 화면 파일 | Cloud Run 요청으로 나간다. 처음 열 때 파일 다섯 개(약 45KB), 다시 열 때는 "바뀌었는지" 묻는 작은 요청 다섯 번 |
| 결과 조회 | 검사 한 번에 조회가 여러 번 간다(보통 몇 번, 길면 60초 동안 스무 번 남짓). 조회마다 Cloud Run 요청 1번, Firestore 읽기 1번 |
| 버킷 CORS | 설정 자체에는 요금이 없다. 사전 요청(`OPTIONS`)이 요금에서 어떤 작업으로 세어지는지는 확인하지 못했다. 가격 페이지를 본다 |

화면이 생기면 `curl`을 쓸 때보다 쓰기 쉬워져 사용량이 늘 수 있습니다. 요금의 상한을 정하는 것은 3단계와 같습니다(9-10). `--max-instances=2`, 업로드 주소의 하루 상한, 예산 알림입니다.

### 10-10. 정리

4단계에서 바꾼 것만 되돌리는 명령입니다.

```bash
gcloud storage buckets update gs://$BUCKET --clear-cors                    # 버킷의 CORS 설정을 지운다
gcloud run revisions list --service=$SERVICE --region=$REGION              # 리비전 목록에서 3단계 리비전의 이름을 본다
gcloud run services update-traffic $SERVICE --region=$REGION \
  --to-revisions=<3단계 리비전 이름>=100                                    # 요청을 3단계 리비전으로 되돌린다 (화면이 사라지고 /는 다시 404)
```

다시 4단계로 돌아오려면 `gcloud run services update-traffic $SERVICE --region=$REGION --to-latest`를 실행합니다.

### 10-11. 확인한 것과 못 한 것

2026년 12월 17일, 리눅스 컨테이너(파이썬 3.13, node 22)에서 확인했습니다.

**직접 돌려 확인한 것**

- 자동 테스트 211개. 에뮬레이터 없이 돌려 198개 통과에 13개 건너뜀입니다. 3단계까지의 186개는 그대로이고(경로 목록을 보는 두 개에 `/v1/site-config`를 더했습니다), 새로 쓴 것이 `tests/test_site.py`의 25개입니다.
- 화면 동작 테스트 21개(`tests/js/`). 가짜 서버와 가짜 시계를 끼워, 업로드 흐름의 순서와 헤더, 조회 간격과 60초 포기, 호출 제한에 걸렸을 때, 버킷이 거절했을 때(크기 초과, 만료), 버킷이 막혀 직접 보내는 길로 바뀔 때, 취소, 서버 오류 문구, 결과를 말로 바꾸는 부분을 확인했습니다.
- 화면의 논리를 실제로 띄운 서버에 붙여 보기. 브라우저 대신 `node`가 `logic.mjs`를 그대로 실행해 로컬 서버에 요청을 보냈습니다. 워터마크를 넣은 이미지는 "검출되었습니다"(48/48, 담긴 숫자 1234), 원본은 "찾지 못했습니다"(18/48), 이미지가 아닌 파일은 서버의 안내 문구가 나왔습니다. 업로드 흐름이 꺼진 상태(직접 보내는 길)에서만 했습니다.
- 버튼과 끌어다 놓기가 화면 전환으로 이어지는지. 가상 브라우저(jsdom)에 `index.html`과 `app.js`를 그대로 올리고 로컬 서버에 붙여, 파일 선택, 끌어다 놓기, 취소, 다시 시도, 예시 보기, 형식이 다른 파일의 안내, 결과 화면의 문구와 막대 값, 초점 이동을 확인했습니다. jsdom은 화면을 그리지 않으므로 모양은 확인하지 못합니다. 한 번 돌려 본 것이고 저장소의 테스트에는 넣지 않았습니다(패키지 설치가 필요해서).
- 서버가 화면과 파일을 내주는 것. `/`가 HTML로, 스크립트가 `text/javascript`로 나가고 보안 헤더가 붙는 것을 `curl`로 봤습니다. `smoke_test.sh`도 통과했습니다.
- 화면이 부르는 경로가 실제로 있는 경로인지, 화면 파일에 비밀이 없는지, 페이지에 정책이 막을 것이 없는지, 버킷 CORS 파일이 서버가 알려 주는 헤더를 다 허용하는지: 자동 테스트로 확인.

**못 한 것**

- **실제 브라우저에서 화면을 열어 보지 못했습니다.** 작업 환경에 브라우저가 없었습니다. 그래서 화면의 모양(배치, 색, 다크 모드, 좁은 화면), 끌어다 놓기와 붙여 넣기, 미리 보기, Tab 키 이동과 화면 낭독기, 브라우저가 CSP를 실제로 적용했을 때 막히는 것이 없는지는 눈으로 확인하지 못했습니다. 10-7의 브라우저 확인 목록이 이 부분을 처음 확인하는 자리입니다.
- 버킷 CORS. 실제 버킷에 걸어 브라우저의 PUT이 통과하는지 확인하지 못했습니다. 설정 파일의 형식, "PUT은 항상 사전 요청을 한다"는 것, `responseHeader`의 뜻은 문서(10-13)와 대조했고, `--cors-file`과 `--clear-cors` 옵션은 gcloud 570.0.0의 도움말과 대조했습니다. 10-7의 `OPTIONS` 명령의 결과도 실제로 보지 못했습니다.
- 에뮬레이터. 이번에는 띄우지 않아서 13개가 건너뛰어졌고, 업로드 흐름을 화면 논리로 끝까지 돌려 보지 못했습니다. `docker-compose.yml`에 더한 `-cors-headers` 옵션은 fake-gcs-server의 소스(10-13)에서 이름과 뜻만 확인했습니다.
- 실제 GCP. 10-6의 명령은 실행해 보지 못했습니다.
- 컨테이너 이미지. 이번에는 빌드하지 않았습니다. `Dockerfile`이 `app` 폴더를 통째로 복사하고 `.dockerignore`가 화면 파일을 빼지 않는다는 것만 테스트로 확인했습니다.
- 접근성 자동 검사 도구로 점검하지 못했습니다.

### 10-12. 알려진 한계

- 이미지만 확인합니다. 텍스트 워터마크는 검출 API 자체가 없습니다.
- 확인 화면에서는 워터마크를 넣을 수 없습니다(10-2). 6단계부터는 워터마크 넣기 화면(`/embed`, 12장)에서 넣을 수 있습니다.
- 화면의 문구는 한국어뿐입니다.
- 화면이 올리기 전에 걸러 내는 것은 형식과 용량뿐입니다. 가로세로가 너무 크거나 작은 이미지는 서버가 거절합니다. 업로드 흐름에서는 버킷에 올라간 뒤에야 `failed`로 알게 됩니다.
- CORS가 막혀 직접 보내는 길로 바뀌면, 주소만 받고 올리지 않은 작업이 `pending`으로 남고 하루 상한을 한 칸 씁니다(10-3).
- 화면은 60초가 지나면 그만 기다립니다. 그 뒤에 검출이 끝나 결과가 기록돼도 화면은 다시 보지 않습니다. "다시 시도"는 파일을 새로 올립니다.
- 결과 조회가 읽기 호출 제한(주소별 분당 120번)에 들어갑니다. 한 주소(같은 공유기) 뒤에서 여러 사람이 동시에 쓰면 조회가 잠깐씩 쉬어 갈 수 있습니다.
- "하루쯤 뒤에 지워진다", "기록은 7일 뒤에 지워진다"는 화면의 안내는 8-4의 버킷 자동 삭제 규칙과 Firestore TTL이 걸려 있다는 전제입니다. 앱이 그 설정을 직접 확인하지는 않습니다.
- 보안 헤더는 화면에만 붙습니다. `/docs`에는 없습니다(10-4).
- 화면 파일은 쓸 때마다 서버에 "바뀌었는지" 묻습니다. 방문이 많아지면 파일 이름에 버전을 넣고 오래 기억하게 하는 편이 낫습니다.
- 서비스 주소가 바뀌면 버킷 CORS의 `origin`을 다시 걸어야 합니다.

### 10-13. 참고

- Cloud Storage의 CORS. 사전 요청이 어떻게 처리되는지와 설정 항목의 뜻
  https://docs.cloud.google.com/storage/docs/cross-origin
- 버킷에 CORS 설정을 거는 방법과 예시
  https://docs.cloud.google.com/storage/docs/cors-configurations
- 로컬 저장소 에뮬레이터(fake-gcs-server). `-cors-headers` 옵션은 소스의 `internal/config/config.go`에 있다
  https://github.com/fsouza/fake-gcs-server

## 11. 5단계: C2PA 검증

4단계까지 이 서비스가 찾는 것은 이 서비스가 직접 넣은 워터마크 하나였습니다.
5단계는 올라온 이미지에 C2PA 정보(콘텐츠 자격 증명, Content Credentials)가 붙어 있는지 읽고, 그 서명을 검증해 워터마크 결과 옆에 함께 돌려줍니다.
워터마크 검출은 그대로입니다. 결과에 `c2pa`라는 항목이 하나 더 생겼습니다.

| | 넣은 것 | 어디에 |
|---|---|---|
| 검증 | 파일에서 C2PA 기록을 읽고 서명과 내용을 검증해 다섯 가지 상태로 정리 | `app/c2pa_check.py` |
| 검증 | 검증기가 없거나 실패해도 워터마크 결과는 그대로 나가게 하는 얇은 층 | `app/provenance.py` |
| 신뢰 목록 | 어떤 서명자를 믿을지 정하는 인증서 목록 다섯 파일 | `app/c2pa_trust/`, 11-3 |
| API | `/v1/detect`와 업로드 흐름의 검출 결과에 `c2pa` 항목 | `app/main.py`, `app/upload_flow.py`, `app/images.py` |
| 설정 | 검증을 끄는 스위치 `WM_C2PA` | `app/config.py` |
| 화면 | 결과 화면의 "콘텐츠 자격 증명 (C2PA)" 칸, 안내와 자주 묻는 질문 | `app/static/` |
| 확인 | 떠 있는 서비스에 시험 파일을 보내 확인하는 스크립트 | `scripts/c2pa_check.py` |
| 테스트 | 시험용 인증서로 서명한 이미지를 만들어 돌리는 테스트 | `tests/test_c2pa.py`, `tests/c2pa_tools.py` |

GCP에 새로 만들 리소스는 없습니다. 새 이미지를 배포하면 끝입니다(11-7).
Google의 SynthID 같은 다른 회사의 워터마크는 여기서 다루지 않습니다. 넣지 않은 것은 11-13에 적었습니다.

### 11-1. 워터마크와 C2PA는 무엇이 다른가

둘 다 "이 이미지가 어디서 왔는가"에 답하려는 기술이지만 방식이 반대입니다.

| | 워터마크 (1~4단계) | C2PA (5단계) |
|---|---|---|
| 어디에 있나 | 화소 안에 숨어 있다 | 파일 안에 별도의 기록(매니페스트)으로 붙어 있다 |
| 무엇을 담나 | 이 서비스가 넣은 숫자 하나 | 누가 서명했는지, 어떤 도구로 만들었는지, AI가 만들었는지, 어떤 편집을 거쳤는지 |
| 누가 확인할 수 있나 | 비밀키를 가진 쪽만 | 누구나. 공개된 인증서로 서명을 검증한다 |
| 다시 저장하면 | 화소가 남는 한 남는다(크기 변경, 자르기, 회전에는 약하다. 6장) | 사라진다. 메신저, SNS, 화면 캡처, 형식 변환을 거치면 대부분 지워진다 |
| 내용을 바꾸면 | 판정이 흐려질 뿐 바뀐 것을 알려 주지 않는다 | 서명이 깨져 바뀐 것이 드러난다 |
| "없다"의 뜻 | 넣지 않았거나 읽지 못했다 | 처음부터 없었거나 중간에 지워졌다 |

그래서 둘은 서로를 대신하지 못하고, 이 서비스도 따로따로 판정합니다.
워터마크가 든 이미지에 C2PA가 없을 수 있고, C2PA가 붙은 이미지에 이 서비스의 워터마크가 없을 수 있습니다.
`/v1/embed`가 돌려주는 PNG는 화소만 새로 저장한 것이라, 원본에 C2PA가 있었더라도 결과물에는 남지 않습니다.

C2PA 기록은 이렇게 생겼습니다.

```
매니페스트 = 주장들(만든 도구, 출처 유형, 작업 기록, 재료로 쓴 파일, 이미지 내용의 해시)
           + 그 주장들에 대한 서명 (서명자의 인증서와, 있다면 서명 시각을 증명하는 타임스탬프)
```

검증은 세 가지를 봅니다. 서명이 주장과 맞는가, 주장에 적힌 해시가 지금 이미지 내용과 맞는가, 서명에 쓴 인증서가 믿을 수 있는 발급자에게서 나왔는가.
앞의 둘은 파일만 있으면 계산할 수 있고, 마지막은 "믿는 발급자의 목록"이 있어야 합니다(11-3).

### 11-2. 다섯 가지 상태와 응답의 모양

검증에는 C2PA의 공식 구현(c2pa-rs)을 파이썬에서 부르는 [c2pa-python](https://github.com/contentauth/c2pa-python) 0.39.1(MIT 또는 Apache 2.0)을 씁니다.
직접 구현하지 않은 이유는 검증 규칙이 길고 자주 바뀌기 때문입니다. 무엇을 실패로 볼지는 라이브러리의 판정(`validation_state`)을 그대로 따릅니다.

| `status` | 화면의 표시 | 뜻 |
|---|---|---|
| `none` | 정보 없음 | 파일에 C2PA 기록이 없다 |
| `trusted` | 확인됨 | 서명과 내용이 맞고, 서명자가 신뢰 목록에 있다. `trust_list`에 어느 목록인지 적힌다 |
| `valid` | 서명자 미확인 | 서명과 내용은 맞지만 서명자가 신뢰 목록에 없다. 인증서는 누구나 만들 수 있으므로 누가 보증하는지 알 수 없다 |
| `invalid` | 검증 실패 | 서명한 뒤에 이미지나 기록이 바뀌었거나, 서명이나 인증서가 올바르지 않다. `issues`에 이유가 적힌다 |
| `unavailable` | 확인 못 함 | 검증 자체를 하지 못했다. 기록이 파일 밖 주소에 있거나(`reason: "remote_manifest"`), 검증 중에 오류가 났다 |

`valid`인 응답의 예시입니다. 워터마크 결과(2장의 예시)와 같은 JSON 안에 `c2pa`가 함께 들어옵니다.

```json
{"detected": false, "message": null, "matched_bits": 18, "total_bits": 48, "…": "…",
 "c2pa": {
   "status": "valid",
   "trust_list": null,
   "signer": {"issuer": "시험용 서명 회사", "common_name": "시험용 서명 회사 서명 인증서",
              "algorithm": "Es256", "signed_at": null},
   "claim_generator": "시험용 생성 도구 1.0",
   "title": "시험 이미지",
   "actions": ["c2pa.created"],
   "digital_source_types": ["trainedAlgorithmicMedia"],
   "ai_generated": true,
   "ingredient_count": 0,
   "manifest_count": 1,
   "issues": [],
   "method": "c2pa-python 0.39.1"
 }}
```

| 항목 | 뜻 |
|---|---|
| `trust_list` | `trusted`일 때 `"c2pa"`(공식 목록) 또는 `"interim"`(임시 목록). 그 밖에는 `null` |
| `signer` | 서명에 쓴 인증서에 적힌 조직(`issuer`)과 이름(`common_name`), 서명 방식, 타임스탬프가 증명한 서명 시각(`signed_at`. 타임스탬프가 없으면 `null`) |
| `claim_generator` | 기록을 만든 도구의 이름과 버전 |
| `actions` | 작업 기록. `c2pa.created`(새로 만듦), `c2pa.edited`(편집) 같은 값 |
| `digital_source_types` | 출처 유형. `trainedAlgorithmicMedia`(AI가 생성), `digitalCapture`(카메라로 촬영) 같은 값 |
| `ai_generated` | 출처 유형에 AI 생성을 뜻하는 값이 있으면 `true`. 기록에 그렇게 적혀 있다는 뜻이고, 이 서비스가 판정한 것이 아니다 |
| `ingredient_count` | 이 이미지를 만들 때 가져다 쓴 다른 파일의 수 |
| `manifest_count` | 파일에 든 매니페스트의 수. 편집을 거칠 때마다 하나씩 쌓인다 |
| `issues` | 검증에서 걸린 것의 코드와 설명. 예: `assertion.dataHash.mismatch`(서명한 뒤에 이미지 내용이 바뀜) |
| `method` | 검증에 쓴 라이브러리와 버전 |

`none`과 `unavailable`은 `{"status": "none", "method": "…"}`처럼 짧게 옵니다.
읽을 때 기억할 것이 두 가지 있습니다.

- 기록에 적힌 내용(도구 이름, AI 여부)은 서명자가 적은 것입니다. 서명이 `trusted`여도 "그 서명자가 그렇게 적었다"까지만 확인된 것입니다.
- `invalid`일 때는 적힌 내용을 믿으면 안 됩니다. 화면도 이때는 "AI가 만들었다고 적혀 있다"는 말을 요약에 쓰지 않습니다.

### 11-3. 신뢰 목록

서명은 누구나 할 수 있습니다. 인증서를 스스로 만들어 서명하면 서명과 내용이 맞는 파일(`valid`)이 나옵니다(`scripts/c2pa_check.py`가 그렇게 시험 파일을 만듭니다).
"믿을 수 있는 서명자"인지는 인증서를 내준 발급자가 신뢰 목록에 있는지로 가립니다. 저장소에 두 가지 목록을 넣었습니다.

| 목록 | 파일 | 내용 |
|---|---|---|
| 공식 C2PA 신뢰 목록 (`c2pa`) | `C2PA-TRUST-LIST.pem`, `C2PA-TSA-TRUST-LIST.pem` | C2PA 적합성 프로그램이 관리하는 목록. 서명 인증서를 내주는 발급자 34개와, 타임스탬프 기관의 발급자 24개 |
| 임시 신뢰 목록 (`interim`) | `interim-anchors.pem`, `interim-allowed.pem`, `interim-store.cfg` | 공식 목록이 생기기 전에 쓰이던 목록. 2026년 1월 1일에 동결됐다. 발급자 27개와, 발급자와 상관없이 그 자체로 믿는 서명 인증서 115개 |

파일의 출처, 받은 날(2026년 12월 17일), 체크섬, 사용 조건은 `app/c2pa_trust/README.md`에 있습니다. 내용은 고치지 않았습니다.

검증은 목록마다 한 번씩, 많으면 두 번 합니다. 먼저 공식 목록으로 검증하고, 거기서 `valid`(서명은 맞는데 목록에 없음)가 나왔을 때만 임시 목록으로 한 번 더 합니다.
두 목록을 한꺼번에 넣지 않은 이유는 어느 목록으로 믿게 됐는지를 구분해 보여 주기 위해서입니다. 임시 목록은 더 늘어나지 않는 옛 목록이라 화면에도 그렇게 적습니다.
두 목록 모두에 있는 서명자는 공식 목록으로 보고합니다.

서명자의 발급자는 서명자 목록에, 타임스탬프 기관의 발급자는 타임스탬프 목록에 있어야 합니다. 타임스탬프 목록에만 있는 발급자가 서명한 파일은 `trusted`가 되지 않습니다.

### 11-4. 올라온 파일을 다룰 때 조심한 것

C2PA 기록은 파일을 만든 쪽이 마음대로 적을 수 있는 입력입니다. 그래서 이렇게 했습니다.

- **파일이 가리키는 주소로 받으러 가지 않습니다.** C2PA는 기록을 파일 안에 넣는 대신 "기록은 이 주소에 있다"고만 적을 수 있습니다. 서버가 그 주소로 요청을 보내면, 파일을 올린 사람이 서버를 시켜 내부 주소를 찌르게 할 수 있습니다(SSRF). 라이브러리의 기본값은 받으러 가는 것이라 설정으로 껐습니다(`remote_manifest_fetch: false`). 이런 파일은 `unavailable`과 `reason: "remote_manifest"`로 답하고, 그 주소는 응답에 싣지 않습니다.
- **인증서 폐기 확인(OCSP)을 위해 밖으로 나가지 않습니다.** 같은 이유입니다. 그 대신 폐기된 인증서를 알아채지 못합니다(11-13).
- **검증 중에 바깥으로 나가는 요청이 없습니다.** 신뢰 목록은 이미지 안의 파일에서 읽습니다. Cloud Run에서 밖으로 나가는 길을 막아도 동작합니다.
- **글자를 다듬어 돌려줍니다.** 서명자 이름, 도구 이름, 제목은 보이지 않는 제어 문자를 빼고 200자에서 자릅니다. 목록(작업 기록, 걸린 것 등)은 10개까지만 싣습니다. 화면은 이 글자를 `textContent`로만 넣습니다(10-8).
- **C2PA 검증이 실패해도 워터마크 결과는 나갑니다.** 검증기 안에서 어떤 오류가 나도 `c2pa`가 `{"status": "unavailable"}`이 될 뿐이고, 요청은 200으로 끝납니다. 업로드 흐름의 작업도 `done`으로 끝납니다. 로그에는 `c2pa_failed` 이벤트가 남습니다.
- **깨진 기록은 서버 오류가 아니라 `invalid`입니다.** 기록의 바이트를 망가뜨린 파일은 `issues`에 `manifest.unreadable`을 담아 답합니다.
- **거절된 파일은 검증하지 않습니다.** 형식, 용량, 화소 수 검사(1단계)를 통과한 파일만 검증기로 갑니다. 검증기는 디코딩한 화소가 아니라 올라온 바이트 그대로를 받습니다. 기록이 화소가 아니라 파일에 붙어 있기 때문입니다.

### 11-5. 달라진 동작

| 경로 | 달라진 점 |
|---|---|
| `POST /v1/detect` | 응답에 `c2pa` 항목이 생김. 나머지 항목은 그대로 |
| `GET /v1/jobs/{job_id}` | `done`인 작업의 `result`에 `c2pa` 항목이 생김. 5단계 이전에 끝난 작업에는 없다 |
| `POST /internal/pubsub/push` | 검출할 때 내려받은 파일로 C2PA 검증도 함께 한다. Firestore의 작업 기록에 결과가 함께 저장된다 |
| `GET /` | 결과 화면에 "콘텐츠 자격 증명 (C2PA)" 칸이 생김. 안내 문구와 자주 묻는 질문에 C2PA 설명이 더해짐 |
| `POST /v1/embed` | 그대로. 돌려주는 PNG에는 C2PA가 없다(11-1) |

설정이 하나 생겼습니다.

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `WM_C2PA` | `on` | `off`로 두면 C2PA 검증을 하지 않고 `c2pa-python`도 불러오지 않는다. 응답에서 `c2pa` 항목이 빠지고 화면의 칸도 숨는다. `on`, `off`가 아닌 값이면 서버가 뜨지 않는다 |

화면의 결과에는 워터마크 판정 아래에 C2PA 칸이 따로 나옵니다. 상태 표시(정보 없음, 확인됨, 서명자 미확인, 검증 실패, 확인 못 함)와 한두 문장의 설명이 있고, "자격 증명 자세히 보기"를 열면 서명자, 신뢰 목록, 서명 시각, 기록을 만든 도구, 출처 유형, 작업 기록이 나옵니다.
문구에서 조심한 것은 이렇습니다.

- "정보 없음"에는 "정보가 없다는 것만으로 AI가 만들지 않았다고 볼 수는 없습니다"를 붙였습니다. C2PA는 쉽게 지워지기 때문입니다.
- "확인됨"에는 "기록의 내용은 서명자가 적은 것이고, 이 서비스가 사실인지 확인한 것은 아닙니다"를 붙였습니다.
- "찾지 못한 예시 보기"의 C2PA 칸은 꾸며 낸 예시입니다. 실제 회사의 이름을 쓰지 않았습니다.

화면 파일은 이제 합쳐서 약 60KB입니다(4단계에서는 약 45KB).

### 11-6. 로컬에서 확인

```bash
pip install -r requirements-dev.txt                 # c2pa-python이 새로 들어왔으므로 다시 설치한다 (3장의 가상 환경 안에서)
python -m pytest                                    # 252개 (에뮬레이터가 필요한 13개는 건너뛴다). node가 있으면 화면 테스트 32개도 돌려 준다
uvicorn app.main:app --port 8080                    # 서버를 띄운다
```

다른 터미널에서 확인합니다.

```bash
curl -s -F "image=@samples/sample.jpg" http://localhost:8080/v1/detect   # 응답 끝에 "c2pa":{"status":"valid", … 가 보인다
python3 scripts/c2pa_check.py http://localhost:8080 --save out           # 시험 파일을 만들어 보내고 여섯 가지를 확인한다. 만든 파일은 out/에 남는다
```

`samples/sample.jpg`에는 이 파일을 만든 도구가 붙인 C2PA 기록이 원래 들어 있습니다. 그 서명자가 두 신뢰 목록에 없어서 `valid`(서명자 미확인)로 나옵니다.
`c2pa_check.py`는 이렇게 찍으면 통과입니다.

```
시험 파일을 out/ 에 남겼습니다: plain.jpg, signed.jpg, changed.jpg, remote.jpg
대상: http://localhost:8080
  통과  C2PA가 없는 파일은 none  ({"status": "none", "method": "c2pa-python 0.39.1"})
  통과  모르는 서명자가 서명한 파일은 valid (trusted가 아님)  (status=valid)
  통과  서명자와 도구, AI 생성 표시를 읽어 낸다  ({"signer": {"issuer": "확인용 서명자", …}, "claim_generator": "c2pa_check.py 1.0", "ai_generated": true})
  통과  서명 뒤에 내용이 바뀐 파일은 invalid  (status=invalid, issues=['assertion.dataHash.mismatch'])
  통과  기록이 바깥 주소에 있는 파일은 받으러 가지 않고 unavailable  ({"status": "unavailable", "reason": "remote_manifest", "method": "c2pa-python 0.39.1"})
  통과  저장소의 sample.jpg에 원래 들어 있는 기록을 읽고 서명을 검증한다  (status=valid, 도구=…)
모두 통과
```

`out/`에 남은 파일(`plain.jpg`, `signed.jpg`, `changed.jpg`, `remote.jpg`)을 브라우저에서 `http://localhost:8080/`에 끌어다 놓으면 화면에서 정보 없음, 서명자 미확인, 검증 실패, 확인 못 함의 네 가지 표시를 볼 수 있습니다. `out/`은 확인이 끝나면 지웁니다. 커밋하지 않습니다.

C2PA 검증 없이 띄우려면 `WM_C2PA=off uvicorn app.main:app --port 8080`으로 띄웁니다.

### 11-7. GCP에 적용하기

10장까지 마친 상태에서 시작합니다. 4-1과 8-4 ⓪, 10-6 ⓪의 변수가 설정돼 있어야 합니다.
할 일은 새 이미지를 빌드해 배포하는 것 하나입니다. 버킷, 토픽, Firestore, 비밀, 권한, 알림은 건드리지 않습니다.

```bash
export IMAGE_V5=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v5   # 5단계 이미지의 주소

gcloud builds submit --tag=$IMAGE_V5 .                          # 5단계 코드를 빌드해 v5 태그로 저장한다 (c2pa-python을 새로 받으므로 설치 층이 다시 만들어진다)
gcloud run deploy $SERVICE --image=$IMAGE_V5 --region=$REGION   # 이미지만 바꾼다
```

이미지만 지정하면 환경 변수, 비밀, 서비스 계정, 메모리 같은 나머지 설정은 그대로 남습니다. 새로 넣을 환경 변수는 없습니다(`WM_C2PA`의 기본값이 `on`입니다).
신뢰 목록은 `app/c2pa_trust/`에 있고 `Dockerfile`이 `app` 폴더를 통째로 복사하므로 이미지에 함께 들어갑니다.
9-8로 서비스를 둘로 나눴다면 워커 서비스에도 같은 이미지를 배포해야 업로드 흐름의 결과에 `c2pa`가 붙습니다.

배포한 뒤 C2PA 검증만 끄고 싶으면 이렇게 합니다. 다시 켤 때는 `--remove-env-vars=WM_C2PA`입니다.

```bash
gcloud run services update $SERVICE --region=$REGION --update-env-vars=WM_C2PA=off   # 새 리비전이 뜨고, 응답에서 c2pa가 빠진다
```

PR이 병합되면 병합 커밋에 `stage-5` 태그를 답니다.

```bash
git checkout main && git pull                       # 병합된 main을 받는다
git tag -a stage-5 -m "5단계: C2PA 검증"            # 태그를 단다
git push origin stage-5                             # 태그를 올린다
```

### 11-8. 확인

먼저 명령으로 확인합니다.

```bash
API_KEY=$API_KEY bash scripts/smoke_test.sh $URL                                 # 1단계 확인이 그대로 통과해야 한다
curl -s -F "image=@samples/sample.jpg" $URL/v1/detect                            # 응답에 "c2pa":{"status":"valid" 가 있어야 한다
python3 scripts/c2pa_check.py $URL --save out                                    # 여섯 가지 확인. 마지막 줄이 "모두 통과"
```

`c2pa_check.py`는 서명한 시험 파일을 만들어야 해서, 돌리는 컴퓨터에 `c2pa-python`, `Pillow`가 깔려 있어야 합니다(`pip install -r requirements.txt`). 파이썬 3.10 이상에서 돕니다.
깔기 어려우면 둘째 줄의 `curl`만으로도 검증기가 떠 있는지는 알 수 있습니다. 서비스가 비공개라면 `TOKEN=$(gcloud auth print-identity-token)`을 앞에 붙입니다.

업로드 흐름의 결과에도 붙는지는 8-5의 스크립트(`scripts/upload_flow_test.py`)가 찍는 결과에서 `c2pa`를 찾아봅니다.

그다음 브라우저에서 확인합니다.

1. `$URL`을 열고 `samples/sample.jpg`를 올린다. 워터마크는 "찾지 못했습니다", 그 아래 C2PA 칸은 "서명자 미확인"이 나온다.
2. `out/plain.jpg`를 올린다. C2PA 칸이 "정보 없음"이다.
3. `out/changed.jpg`를 올린다. "검증 실패"와 "서명한 뒤에 이미지 내용이 바뀌었습니다"가 나온다.
4. `out/remote.jpg`를 올린다. "확인 못 함"과 "C2PA 정보가 파일 밖에 있습니다"가 나온다.
5. 워터마크를 넣은 이미지(`marked.png`)를 올린다. 워터마크는 "검출되었습니다", C2PA 칸은 "정보 없음"이다.
6. "자격 증명 자세히 보기"를 열어 서명자, 신뢰 목록, 기록을 만든 도구가 읽히는지 본다.
7. 개발자 도구(F12)의 콘솔에 빨간 줄이 없는지, 다크 모드와 좁은 창에서 C2PA 칸이 깨지지 않는지 본다.

**"확인됨"은 실제 제품의 파일로 봅니다.** 신뢰 목록에 있는 발급자의 인증서는 직접 만들 수 없기 때문에 스크립트로는 이 상태를 만들지 못합니다.
콘텐츠 자격 증명을 붙여 주는 제품(일부 이미지 생성 서비스, 편집 도구, 카메라)에서 **원본 파일 그대로** 내려받아 올립니다. 메신저로 받거나 화면을 캡처한 파일은 기록이 지워져 "정보 없음"이 나옵니다.
같은 파일을 Content Credentials의 공개 검증 사이트(11-14)에 올려 결과를 견주어 보면, 서명자와 신뢰 여부가 같게 나오는지 확인할 수 있습니다.
"서명자 미확인"이 나오면 그 제품의 발급자가 저장소에 넣은 목록(받은 날 기준)에 없는 것입니다. 11-9로 목록을 새로 받아 봅니다.

막히면 이렇게 좁혀 갑니다.

| 증상 | 볼 곳 |
|---|---|
| 응답에 `c2pa`가 없음 | 옛 이미지가 떠 있거나 `WM_C2PA=off`다. `gcloud run services describe $SERVICE --region=$REGION --format='value(spec.template.spec.containers[0].image)'`로 이미지가 v5인지, 환경 변수에 `WM_C2PA`가 있는지 본다 |
| 화면에 C2PA 칸이 안 보임 | 위와 같다. 또는 브라우저가 옛 화면 파일을 쥐고 있다. 새로 고침한다 |
| 모든 파일이 `unavailable` | 로그에서 `c2pa_failed`를 찾는다(로그 보는 법은 9-7). 신뢰 목록 파일이 이미지에 빠졌을 수 있다 |
| 서버가 뜨지 않음 | 로그의 `WM_C2PA는 on 또는 off여야 합니다`. 값을 고친다 |
| 업로드 흐름의 결과에만 `c2pa`가 없음 | 9-8로 나눈 워커 서비스가 옛 이미지다 |
| 빌드에서 `c2pa-python` 설치 실패 | 기본 이미지를 바꿨는지 본다. 리눅스용 휠은 glibc 2.28 이상을 요구한다. Alpine 같은 musl 이미지에는 맞는 휠이 없다 |

### 11-9. 신뢰 목록 새로 받기

공식 목록에는 새 발급자가 계속 추가됩니다. 목록이 낡으면 새 제품의 서명이 "서명자 미확인"으로 나옵니다. 임시 목록은 동결되어 바뀌지 않습니다.

```bash
cd app/c2pa_trust
RAW=https://raw.githubusercontent.com
curl -fsSL -o C2PA-TRUST-LIST.pem     $RAW/c2pa-org/conformance-public/main/trust-list/C2PA-TRUST-LIST.pem       # 공식 목록
curl -fsSL -o C2PA-TSA-TRUST-LIST.pem $RAW/c2pa-org/conformance-public/main/trust-list/C2PA-TSA-TRUST-LIST.pem   # 공식 타임스탬프 기관 목록
sha256sum C2PA-TRUST-LIST.pem C2PA-TSA-TRUST-LIST.pem          # 새 체크섬을 본다
grep -c "BEGIN CERTIFICATE" C2PA-TRUST-LIST.pem C2PA-TSA-TRUST-LIST.pem   # 인증서 수를 본다
git diff --stat .                                              # 무엇이 바뀌었는지 본다
cd ../..
```

받은 뒤에 할 일입니다.

1. `git diff app/c2pa_trust/`로 더해지고 빠진 발급자를 훑어본다. 신뢰 목록을 바꾸는 것은 "누구의 서명을 믿을지"를 바꾸는 일이다.
2. `app/c2pa_trust/README.md`의 표에서 받은 날, 인증서 수, SHA-256을 고친다. 체크섬이 표와 다르면 테스트(`test_bundled_trust_files_match_the_checksums_written_beside_them`)가 실패한다. 파일이 모르는 사이에 바뀌는 것을 막는 장치다.
3. `python -m pytest`를 돌린다.
4. 11-7처럼 이미지를 다시 빌드해 배포한다. 목록은 이미지 안에 있으므로 배포해야 반영된다.

임시 목록을 다시 받아야 한다면 같은 방식으로 `$RAW/contentauth/verify-site/main/static/trust/`의 `anchors.pem`, `allowed.pem`, `store.cfg`를 각각 `interim-anchors.pem`, `interim-allowed.pem`, `interim-store.cfg`로 받습니다.
실제 서비스라면 이 일을 사람이 기억해서 하지 않고, 정해진 주기로 받아 바뀌면 PR을 여는 작업으로 만듭니다.

### 11-10. 비용이 생기는 지점

| 무엇이 | 어떻게 |
|---|---|
| 컨테이너 이미지 | `c2pa-python`이 설치된 크기로 약 24MB(함께 깔리는 `cryptography` 등은 별도), 신뢰 목록이 약 0.4MB 늘어난다. 패키지 설치 층이 통째로 새로 저장되므로, v4와 v5를 함께 두면 Artifact Registry의 무료 저장량(월 0.5GB)에 가까워질 수 있다 |
| 검증 시간 | 요청 한 번에 수 밀리초에서 수십 밀리초가 더해진다(이 환경에서 83KB JPEG 약 3ms, 10MB PNG 약 60ms). 워터마크 검출(1024x1024에 약 1초)에 비하면 작다 |
| 메모리 | 라이브러리와 신뢰 목록을 올리는 데 약 20MB. 인스턴스 메모리(1GB)는 그대로 둔다 |
| 바깥 호출 | 없다. 검증하면서 다른 서비스를 부르지 않으므로 호출 요금이 따로 생기지 않는다 |
| Firestore | 작업 기록 하나에 `c2pa` 결과(보통 1KB 안쪽)가 더 저장된다. 쓰기 횟수는 그대로다 |

저장소에 쌓인 양은 이렇게 보고, 안 쓰는 이미지는 이렇게 지웁니다.

```bash
gcloud artifacts docker images list $REGION-docker.pkg.dev/$PROJECT_ID/$REPO --include-tags   # 이미지와 태그 목록
gcloud artifacts repositories describe $REPO --location=$REGION --format='value(sizeBytes)'   # 저장소 전체 크기(바이트)
gcloud artifacts docker images delete $IMAGE_V4 --delete-tags                                 # (선택) 4단계 이미지를 지운다. 지우면 11-11의 되돌리기를 쓸 수 없다
```

### 11-11. 정리

5단계에서 바꾼 것만 되돌리는 명령입니다. GCP에 새로 만든 것이 없으므로 리비전만 되돌리면 됩니다.

```bash
gcloud run revisions list --service=$SERVICE --region=$REGION              # 리비전 목록에서 4단계 리비전의 이름을 본다
gcloud run services update-traffic $SERVICE --region=$REGION \
  --to-revisions=<4단계 리비전 이름>=100                                    # 요청을 4단계 리비전으로 되돌린다 (응답에서 c2pa가 사라진다)
```

다시 5단계로 돌아오려면 `gcloud run services update-traffic $SERVICE --region=$REGION --to-latest`를 실행합니다.
4단계 이미지(v4)를 지우면 이 방법으로 되돌릴 수 없습니다. 그때는 `WM_C2PA=off`로 끕니다(11-7).

### 11-12. 확인한 것과 못 한 것

2026년 12월 17일, 리눅스 컨테이너(파이썬 3.13, node 22)에서 확인했습니다.

**직접 돌려 확인한 것**

- 자동 테스트 252개. 에뮬레이터 없이 돌려 239개 통과에 13개 건너뜀입니다. 4단계까지의 211개는 그대로이고, 새로 쓴 것이 `tests/test_c2pa.py`의 37개와 설정, 화면 파일을 보는 4개입니다.
- 화면 동작 테스트 32개(`tests/js/`). 4단계의 21개에, C2PA 결과를 말로 바꾸는 부분 11개를 더했습니다(다섯 상태의 문구, 검증 실패일 때 AI 문구를 쓰지 않는 것, 모르는 코드와 값을 그대로 보여 주는 것, 시각 표기).
- 시험용 인증서로 서명한 PNG, JPEG, WebP가 각각 읽히고, 서명자를 목록에 넣으면 `trusted`, 넣지 않으면 `valid`, 서명 뒤에 한 바이트를 바꾸면 `invalid`(`assertion.dataHash.mismatch`), 기록을 망가뜨리면 `invalid`(`manifest.unreadable`)가 나오는 것.
- 신뢰 목록의 동작. 공식 목록에만, 임시 목록에만, 양쪽에 있는 서명자가 각각 어느 목록으로 보고되는지. 발급자 없이 서명 인증서만 목록에 있어도 믿는 것(임시 목록의 방식). 타임스탬프 목록에만 있는 발급자는 믿지 않는 것. 저장소에 넣은 실제 목록 다섯 파일이 읽히고, 꾸며 낸 서명자를 믿지 않는 것.
- 기록이 바깥 주소에 있다고 적힌 파일을 받으러 가지 않고 `unavailable`로 답하는 것.
- 실제로 띄운 서버(`uvicorn`, 저장소의 신뢰 목록, 기본 설정)에 `scripts/c2pa_check.py`를 돌려 여섯 가지가 모두 통과하는 것과, `smoke_test.sh`가 그대로 통과하는 것.
- 다른 구현이 만든 파일. C2PA 공식 구현 저장소(c2pa-rs)의 시험용 JPEG 네 개를 띄운 서버에 보냈습니다. 정상 파일 세 개는 `valid`이고 서명자 이름과 타임스탬프가 증명한 서명 시각이 읽혔으며, 일부러 내용을 바꿔 둔 파일은 `invalid`(`assertion.dataHash.mismatch`)였습니다. 이 파일들의 서명자는 시험용이라 `trusted`가 아닌 것이 맞습니다.
- 워터마크와 C2PA가 서로 영향을 주지 않는 것. 워터마크를 넣은 뒤 서명한 파일은 둘 다 확인되고, 그 파일을 다시 저장하면 C2PA만 사라지고 워터마크는 남았습니다. `/v1/embed`의 결과물에는 C2PA가 없었습니다.
- 검증기가 오류를 내도 `/v1/detect`가 200으로 워터마크 결과를 돌려주고, 업로드 흐름의 작업이 `done`으로 끝나는 것(가짜 저장소로 확인).
- `WM_C2PA=off`면 `c2pa` 항목이 빠지는 것, 잘못된 값이면 설정 오류가 나는 것.

**못 한 것**

- **`trusted`가 나오는 실제 제품의 파일을 넣어 보지 못했습니다.** 신뢰 목록에 있는 발급자의 인증서로 서명된 파일을 구하지 못했습니다. 목록에 넣은 시험용 발급자로는 `trusted`를 확인했지만, 저장소에 넣은 실제 목록으로 실제 제품의 서명이 통과하는지는 11-8의 브라우저 확인이 처음 보는 자리입니다.
- 타임스탬프의 신뢰. 시험 파일을 만들 때 타임스탬프 기관에 닿지 못해 타임스탬프가 든 파일을 직접 만들지 못했습니다. 타임스탬프가 든 파일을 읽는 것(서명 시각이 나오는 것)은 위의 공식 시험 파일로 봤지만, 타임스탬프 기관 목록이 판정에 주는 영향은 확인하지 못했습니다.
- 유효 기간이 지난 인증서, 폐기된 인증서로 서명된 파일. 라이브러리가 만료된 인증서로는 서명 자체를 해 주지 않아 시험 파일을 만들지 못했습니다.
- 실제 브라우저에서 C2PA 칸의 모양. 작업 환경에 브라우저가 없었습니다. 문구와 줄의 내용은 테스트로 확인했고, 배치와 색은 눈으로 보지 못했습니다.
- 컨테이너 이미지. 이번에는 빌드하지 않았습니다. `c2pa-python`의 리눅스용 휠이 glibc 2.28 이상을 요구한다는 것과 `python:3.13-slim`이 그보다 새 glibc를 쓴다는 것으로 판단했고, `Dockerfile`이 신뢰 목록 폴더를 함께 복사한다는 것은 테스트로 확인했습니다. 이미지가 실제로 얼마나 커지는지는 재지 못했습니다.
- 에뮬레이터. 띄우지 않아 13개가 건너뛰어졌습니다. 업로드 흐름에 `c2pa`가 붙는 것은 가짜 저장소로만 확인했습니다.
- 실제 GCP. 11-7, 11-10, 11-11의 명령은 실행해 보지 못했습니다.
- 신뢰 목록 파일이 출처 저장소의 어느 커밋의 것인지 기록하지 못했습니다(작업 환경에서 그 저장소들의 커밋 기록을 조회할 수 없었습니다). 그 대신 받은 날과 SHA-256을 적었습니다. 11-9의 주소에서 같은 날 다시 받은 파일과 체크섬이 같은 것은 확인했습니다.
- Windows에서 `scripts/c2pa_check.py`를 돌려 보지 못했습니다.

### 11-13. 알려진 한계

- C2PA 정보는 쉽게 지워집니다. 메신저, SNS, 화면 캡처, 다시 저장, 형식 변환을 거치면 대부분 사라집니다. "정보 없음"은 아무것도 증명하지 않습니다. 반대로 일부러 지우는 것도 한 줄이면 됩니다.
- "확인됨"은 서명자가 누구인지와 서명 뒤에 바뀌지 않았다는 것까지입니다. 기록의 내용(AI 여부 등)이 사실인지는 서명자를 얼마나 믿느냐의 문제입니다.
- 신뢰 목록은 받은 날(2026년 12월 17일) 기준입니다. 그 뒤에 추가된 발급자의 서명은 "서명자 미확인"으로 나오고, 그 뒤에 목록에서 빠진 발급자는 계속 믿습니다. 11-9로 새로 받아야 합니다.
- 인증서 폐기를 확인하지 않습니다. 폐기된 인증서로 서명된 파일도 목록에 발급자가 있으면 "확인됨"이 됩니다. 폐기 확인(OCSP)은 바깥으로 요청을 보내야 해서 껐습니다(11-4). 파일 안에 폐기 확인 응답이 함께 들어 있는 경우를 라이브러리가 어떻게 다루는지는 확인하지 못했습니다.
- 기록이 파일 밖 주소에만 있는 파일은 검증하지 못합니다(`unavailable`). 허용한 주소에서만 받아 오는 방식으로 넓힐 수 있습니다.
- 재료로 쓴 파일(`ingredient`)의 기록은 개수와 검증 실패 여부만 알려 줍니다. 편집 이력을 거슬러 올라가며 보여 주지 않습니다.
- 신원 주장(CAWG. 서명자와 별도로 "만든 사람"을 적는 확장)의 내용은 보여 주지 않습니다.
- 이미지(PNG, JPEG, WebP)만 봅니다. C2PA는 영상, 음성, 문서에도 붙지만 이 서비스가 받는 형식이 이미지뿐입니다.
- C2PA 기록을 새로 붙이는 기능(서명)은 없습니다. 검증만 합니다. `/v1/embed`의 결과물에는 원본의 C2PA가 남지 않습니다.
- 다른 회사의 보이지 않는 워터마크(Google의 SynthID 등)는 검출하지 않습니다. 그런 워터마크는 넣은 회사의 검출기가 있어야 읽을 수 있습니다.
- 검증 결과에 따로 호출 제한을 두지 않았습니다. 검출과 같은 제한(9-2)을 함께 씁니다.
- 라이브러리 버전(0.39.1)을 고정했습니다. C2PA 규격과 검증 규칙이 바뀌면 버전을 올리고 테스트를 다시 돌려야 합니다. 설정 형식(`trust.anchors`)은 이 버전의 소스에서 확인한 것입니다.

### 11-14. 참고

- C2PA 규격. 매니페스트의 구조, 검증 절차, 검증 결과 코드(`assertion.dataHash.mismatch` 등)의 뜻
  https://spec.c2pa.org/
- c2pa-python. 이 단계에서 쓴 라이브러리와 그 문서
  https://github.com/contentauth/c2pa-python
  https://opensource.contentauthenticity.org/docs/c2pa-python
- 공식 C2PA 신뢰 목록과 타임스탬프 기관 목록이 있는 저장소
  https://github.com/c2pa-org/conformance-public
- 임시 신뢰 목록이 있는 저장소. Content Credentials 공개 검증 사이트의 소스이기도 하다
  https://github.com/contentauth/verify-site
- Content Credentials 공개 검증 사이트. 같은 파일을 올려 결과를 견주어 볼 수 있다. 주소는 위 저장소의 README에 적힌 것이고, 이 문서를 쓴 환경에서는 열어 보지 못했다
  https://verify.contentauthenticity.org

## 12. 6단계: 워터마크 넣기 화면

4단계의 화면은 워터마크가 있는지 확인만 했습니다. 워터마크를 넣으려면 `curl`이나 API 문서로 `/v1/embed`를 직접 불러야 했습니다.
6단계는 워터마크를 넣는 화면(`/embed`)을 따로 붙입니다. 이미지를 고르고 함께 넣을 숫자를 넣으면 워터마크가 든 PNG를 내려받습니다.

이 단계에서 서비스의 규칙도 세 가지 바꿨습니다.

1. 삽입에 API 키가 필요 없습니다. 3단계에서 건 삽입용 키를 선택 사항으로 돌려서, 키를 설정하지 않은 서버에서는 누구나 넣을 수 있습니다.
2. 대신 삽입에 하루 상한을 두었습니다. 모든 방문자를 합쳐 하루(UTC) 10건입니다.
3. 업로드 주소의 하루 상한(9-2)을 500건에서 10건으로 줄였습니다.

5단계(C2PA 검증, 11장)와는 따로 만들어 나중에 합쳤습니다. 넣기 화면은 C2PA 검증을 쓰지 않고, 5단계가 고친 확인 화면의 파일도 건드리지 않습니다.

| | 넣은 것 | 어디에 |
|---|---|---|
| 화면 | 넣기 폼, 넣는 중, 결과(넣기 전과 뒤, 내려받기)의 세 모습. 알아 둘 것 | `app/static/embed.html`, `embed.css` |
| 화면 | 누르고 끌어다 놓는 일을 받는 코드와, 서버와 주고받는 논리를 나눔 | `app/static/embed.js`, `embed-logic.mjs` |
| 서버 | `/embed`로 화면을 내주고, `/v1/site-config`에 삽입에 키가 필요한지(`embed`)와 하루 상한(`embed_daily_limit`)을 더함 | `app/site.py` |
| 서버 | 삽입용 키를 선택 사항으로 바꿈. 키가 없어도 Cloud Run 위에서 삽입을 닫지 않음 | `app/main.py` |
| 서버 | 삽입의 하루 상한(`WM_DAILY_EMBED_LIMIT`, 기본 10). 업로드 주소의 하루 상한 기본값을 10으로 | `app/config.py`, `app/main.py`, `app/limits.py` |
| 확인 화면 | 위쪽 메뉴와 자주 묻는 질문에 넣기 화면으로 가는 링크 | `app/static/index.html` |
| 확인 스크립트 | 키 없이 열린 서버와 키를 건 서버를 구분해 확인 | `scripts/security_check.py`, `scripts/smoke_test.sh` |
| 테스트 | 넣기 화면의 논리, 서버 쪽 약속, 하루 상한을 확인하는 테스트 | `tests/js/embed.test.mjs`, `tests/test_embed_site.py`, `tests/test_hardening.py` |

확인 화면의 파일(`app.js`, `logic.mjs`, `app.css`)은 고치지 않았습니다. 넣기 화면은 그 파일에서 색과 공통 모양, 한도를 받아 오는 코드만 가져다 씁니다.

### 12-1. 누가 넣을 수 있는가 (API 키와 하루 상한)

화면에서 삽입을 부르게 하는 길은 세 가지가 있었습니다.

| 길 | 어떻게 | 얻는 것과 잃는 것 |
|---|---|---|
| ① 쓰는 사람이 화면에 키를 넣는다 | 화면에 키를 넣는 칸을 두고, 넣은 값을 그 요청의 `X-API-Key` 헤더로만 보낸다 | 키를 가진 사람만 넣을 수 있다. 키를 꺼내 붙여 넣어야 해서 쓰기 번거롭다 |
| ② 키 없이 연다 (고른 것) | 서버에 `WM_EMBED_API_KEY`를 설정하지 않는다. 대신 하루 상한을 둔다 | 누구나 바로 쓸 수 있다. "검출됐다"가 "이 서비스 운영자가 넣었다"는 뜻을 잃는다. 요금은 하루 상한이 막는다 |
| ③ 서버에 로그인을 붙인다 | 로그인한 사람의 요청에 서버가 키 없이 삽입을 허용한다 | 계정, 세션, 쿠키, CSRF 방어가 새로 필요하다. 실습의 이 단계에 비해 변경이 크다 |

처음에는 ①로 만들었고, 같은 단계 안에서 ②로 바꿨습니다. ①은 지우지 않았습니다. 서버에 `WM_EMBED_API_KEY`를 설정하면 3단계와 똑같이 키가 있어야 넣을 수 있고, 화면에는 키 칸이 나타납니다.

| 서버 설정 | 삽입 | 화면 |
|---|---|---|
| `WM_EMBED_API_KEY`가 없음 (기본) | 누구나 넣을 수 있다. 로컬과 Cloud Run 위가 같다 | 키 칸이 보이지 않는다 |
| `WM_EMBED_API_KEY`가 있음 | `X-API-Key`가 맞아야 넣는다. 없거나 틀리면 401 | 키 칸이 보이고, 키가 없으면 보내지 않는다 |

5단계까지는 Cloud Run 위에서 키가 없으면 삽입을 503으로 닫았습니다(9-1의 "설정이 없으면 닫는다"). 6단계부터는 키가 없는 것이 "열어 둔다"는 뜻이라 닫지 않습니다. 그래서 실제 서비스를 키 없이 열려면 배포할 때 키 설정을 떼어야 합니다(12-5 ①).

**열어 둔 대신 건 것.** 두 겹입니다.

- 주소별 분당 제한(9-2). 삽입, 검출, 업로드 시작을 합쳐 한 주소에서 1분에 30번입니다. 그대로입니다.
- 삽입의 하루 상한. 모든 방문자를 합쳐 하루(UTC) 10건입니다(`WM_DAILY_EMBED_LIMIT`). 넘으면 429와 `Retry-After`(다음 UTC 자정까지 남은 초)를 돌려주고, 화면은 서버가 적어 보낸 "오늘 워터마크를 넣을 수 있는 횟수(모두 합쳐 하루 10번)를 다 썼습니다"를 그대로 보여 줍니다. 날짜는 UTC 자정, 한국 시간으로 오전 9시에 바뀝니다.

하루 상한에는 실제로 넣어 주는 요청만 셉니다. 틀린 키(키를 건 서버에서), 읽을 수 없는 파일, 너무 작은 이미지, 범위를 벗어난 숫자로 거절된 요청은 세지 않습니다. 키를 건 서버에서도 상한은 똑같이 걸립니다.

세는 곳은 업로드 주소의 상한과 같습니다. 업로드 흐름이 켜진 서버(실제 서비스)에서는 Firestore 문서 `usage/embeds-<날짜>`에 트랜잭션으로 세어서 인스턴스가 여러 개여도 합쳐서 10건입니다. 업로드 흐름이 꺼진 서버(로컬에서 `uvicorn`만 띄웠을 때)에서는 그 프로세스의 메모리에 세고, 서버를 다시 띄우면 0부터 다시 셉니다.

**"검출됨"의 뜻이 달라집니다.** 누구나 넣을 수 있으므로, 확인 화면의 "검출되었습니다"는 "이 서비스로 넣은 워터마크가 있다"는 뜻입니다. 누가 넣었는지는 알려 주지 않습니다. 9-1의 첫 줄이 막으려던 일("아무나 삽입을 불러 우리 워터마크가 찍힌 이미지를 만든다")을 이제는 막지 않고, 하루 10건으로 줄여 둘 뿐입니다. 넣기 화면의 "알아 둘 것"에도 이 내용을 적었습니다.

**키를 건 서버에서 화면이 키를 다루는 방식.** `WM_EMBED_API_KEY`를 설정했을 때만 해당합니다.

- 키는 화면 파일, `/v1/site-config`, `/openapi.json` 어디에도 없습니다. 테스트가 확인합니다.
- 키 칸은 가려지는 입력 칸(`type="password"`)이고 미리 채워 두는 값이 없습니다.
- 넣은 키는 "워터마크 넣기"를 누를 때 한 번 읽어 그 요청의 헤더로만 보냅니다. 주소(`?key=…`)나 폼 필드에 싣지 않습니다. 주소는 로그와 방문 기록에 남기 때문입니다.
- 브라우저 저장소(localStorage, sessionStorage, 쿠키)에 넣지 않습니다. 화면을 새로 열면 다시 넣어야 합니다. "다른 이미지에 넣기"를 누르는 동안에는 칸에 그대로 남아 있습니다.
- 폼에는 `action`이 없고 CSP의 `form-action 'none'`이 걸려 있어, 스크립트가 꺼져 있어도 브라우저가 폼을 어딘가로 제출하지 않습니다.
- 화면이 보내는 곳은 같은 서비스의 `/v1/embed` 하나입니다(CSP의 `connect-src`).
- 앱은 키를 로그에 적지 않습니다. 틀린 키로 거절한 요청은 보낸 주소만 적습니다(`embed_denied`, 9-7).
- 키가 틀리면 서버가 401을 돌려주고, 화면은 키 칸 아래에 "API 키가 맞지 않습니다"라고 알려 줍니다. 틀린 키도 분당 제한에 셉니다.

### 12-2. 화면의 흐름

```
① 넣기 폼 ──(워터마크 넣기)──▶ ② 넣는 중 ──▶ ③ 결과 ──(다른 이미지에 넣기)──▶ ①
   │                              │
   │ 파일이나 숫자가 맞지 않으면     ├─(취소)──▶ ①
   │ 보내지 않고 그 칸 아래에 안내   └─(실패)──▶ ① 서버의 안내 (파일과 숫자는 그대로 남는다)
```

| 부분 | 내용 |
|---|---|
| 이미지 | 끌어다 놓기, 파일 선택, 붙여 넣기. 받는 형식과 용량은 확인 화면과 같다 |
| 함께 넣을 숫자 | 0~65535의 정수. 기본값 0. 확인 화면의 "담긴 숫자"로 다시 읽힌다 |
| 하루 상한 안내 | 버튼 아래에 "모든 방문자를 합쳐 하루 10번까지"라고 적는다. 숫자는 서버 설정에서 받아 온다. 상한이 없으면(0) 보이지 않는다 |
| API 키 | 서버에 삽입용 키를 설정했을 때만 보인다. 기본 설정에서는 칸이 없다 |
| 결과 | 넣기 전과 넣은 뒤의 이미지를 나란히, 파일 이름(`<원래 이름>-watermarked.png`)과 크기, 담긴 숫자, "PNG로 내려받기" |

결과가 PNG인 이유는 워터마크가 JPEG 압축에 깎이지 않게 하기 위해서입니다(2장). 그래서 결과 파일이 원본 JPEG보다 큽니다.
결과 화면은 내려받은 파일을 확인 화면에 올려 보라고 안내합니다. 넣은 숫자가 그대로 읽히면 끝까지 된 것입니다.

하루 상한을 다 쓴 뒤에 누르면 폼으로 돌아와 버튼 위에 서버의 안내가 나옵니다. 고른 파일과 숫자는 그대로 남습니다.

### 12-3. 달라진 동작

| 경로 | 달라진 점 |
|---|---|
| `GET /embed` | 새로 생김. 워터마크 넣기 화면을 돌려준다. 확인 화면과 같은 보안 헤더가 붙는다. `/openapi.json`에는 나오지 않는다 |
| `GET /static/…` | 파일 네 개가 더해짐(`embed.html`, `embed.css`, `embed.js`, `embed-logic.mjs`, 합쳐서 약 32KB) |
| `GET /v1/site-config` | `embed`와 `embed_daily_limit` 값이 더해짐 |
| `GET /` | 위쪽 메뉴에 "워터마크 넣기"가 생기고, 자주 묻는 질문의 마지막 답이 바뀜 |
| `POST /v1/embed` | 서버에 키를 설정하지 않았으면 `X-API-Key` 없이 받는다(Cloud Run 위에서도 503으로 닫지 않는다). 하루 상한을 넘으면 429 |
| `POST /v1/uploads` | 하루 상한의 기본값이 500에서 10으로 줄었다. 넘으면 전과 같이 429 |

`/v1/site-config`에 더해진 두 값은 화면이 키 칸과 상한 안내를 보여 줄지 정합니다.

| 값 | 뜻 | 화면 |
|---|---|---|
| `"embed": "open"` | `WM_EMBED_API_KEY`가 없다. 키 없이 넣을 수 있다 | 키 칸을 숨긴다 |
| `"embed": "key"` | `WM_EMBED_API_KEY`가 설정됐다 | 키 칸을 보여 주고, 키가 없으면 보내지 않는다 |
| `"embed_daily_limit": 10` | 삽입의 하루 상한. 0이면 상한 없음 | 버튼 아래에 횟수를 적는다 |

`embed`는 "키가 필요한가"만 알려 줍니다. 키 자체나 키의 길이 같은 것은 알려 주지 않습니다. 화면이 이 값을 받지 못하면 `"open"`으로 여기고 키 칸 없이 시작합니다. 그 상태에서 서버가 키를 요구하면(401) 화면이 그때 키 칸을 보여 줍니다.
5단계까지 있던 `"off"`(Cloud Run 위에서 키가 없어 삽입이 닫힌 상태)는 없어졌습니다.

설정(환경 변수)은 이렇게 달라졌습니다.

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `WM_DAILY_EMBED_LIMIT` | `10` | 새로 생김. 하루(UTC)에 넣어 주는 워터마크의 전체 상한. 0이면 제한 없음 |
| `WM_DAILY_UPLOAD_LIMIT` | `10` (5단계까지 `500`) | 하루(UTC)에 발급하는 업로드 주소의 전체 상한. 0이면 제한 없음 |
| `WM_EMBED_API_KEY` | 없음 | 비워 두면 누구나 넣을 수 있다. 값을 주면 그 키가 있어야 넣는다 |

**업로드 상한이 10건이 되면 확인 화면은 이렇게 됩니다.** 실제 서비스의 확인 화면은 이미지 하나를 검사할 때마다 업로드 주소를 하나 받습니다(10-3). 그래서 모든 방문자를 합쳐 하루에 10번까지만 화면으로 검사할 수 있습니다. 11번째부터는 `/v1/uploads`가 429를 돌려주고, 화면은 "오늘 받을 수 있는 업로드 수를 넘었습니다. 내일(UTC 기준) 다시 시도해 주세요"를 보여 주고 멈춥니다. 직접 검사(`/v1/detect`)로 넘어가지 않습니다. 직접 검사로 넘어가는 것은 버킷으로 가는 요청이 브라우저에서 막혔을 때뿐입니다(10-3). `curl`로 `/v1/detect`를 직접 부르는 것은 하루 상한과 상관없이 됩니다(분당 제한만 걸립니다).
주소만 받고 파일을 올리지 않은 요청도 한 건으로 셉니다(10-12).

`WM_ROLE=worker`로 띄운 서비스(9-8)에는 이 화면도 없습니다.

### 12-4. 로컬에서 확인

```bash
uvicorn app.main:app --port 8080                  # 서버를 띄운다. 삽입은 키 없이 열려 있고 하루 상한은 10건이다
bash scripts/smoke_test.sh http://localhost:8080  # 다른 터미널에서. 6번째 줄에서 넣기 화면이 나오는지도 본다 (삽입 1건을 쓴다)
python3 scripts/security_check.py http://localhost:8080   # 삽입이 키 없이 열려 있고 하루 상한이 걸려 있는지 본다 (상한을 쓰지 않는다)
```

브라우저에서 `http://localhost:8080/embed`를 엽니다. 키 칸은 없습니다. `samples/sample.jpg`를 고르고 숫자 1234를 넣어 "워터마크 넣기"를 누릅니다.
내려받은 `sample-watermarked.png`를 `http://localhost:8080/`에 올리면 "검출되었습니다"와 담긴 숫자 1234가 나옵니다.

하루 상한을 보려면 상한을 낮춰 띄웁니다. 로컬에서는 메모리에 세므로 서버를 다시 띄우면 처음부터 다시 셉니다.

```bash
WM_DAILY_EMBED_LIMIT=3 uvicorn app.main:app --port 8080   # 하루 3건으로 낮춰 띄운다. 네 번째로 넣으면 화면에 안내가 나온다
```

키를 건 모습을 보려면 키를 주고 띄웁니다.

```bash
WM_EMBED_API_KEY=local-key uvicorn app.main:app --port 8080          # 삽입에 키가 필요한 상태로 띄운다 (local-key는 시험용으로 아무렇게나 정한 값)
API_KEY=local-key bash scripts/smoke_test.sh http://localhost:8080   # 키를 실어 확인한다. 화면에는 키 칸이 나타난다
```

테스트는 10-5와 같은 명령으로 돕니다. 자바스크립트 테스트만 따로 돌리려면 `node --test tests/js/*.test.mjs`를 씁니다.

### 12-5. GCP에 적용하기

11장까지 마친 상태에서 시작합니다. 4-1과 8-4 ⓪, 10-6 ⓪의 변수가 설정돼 있어야 합니다.
할 일은 새 이미지를 배포하면서 삽입용 키 설정을 떼는 것입니다. 버킷, CORS, Firestore, 다른 환경 변수는 건드리지 않습니다.

#### ⓪ 변수

```bash
export IMAGE_V6=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/$SERVICE:v6   # 6단계 이미지의 주소
```

#### ① 새 이미지를 배포하면서 삽입용 키 설정 떼기

```bash
gcloud builds submit --tag=$IMAGE_V6 .                          # 6단계 코드를 빌드해 v6 태그로 저장한다

gcloud run deploy $SERVICE --image=$IMAGE_V6 --region=$REGION \
  --remove-secrets=WM_EMBED_API_KEY                             # 이미지를 바꾸고, 서비스에서 삽입용 키 설정을 뗀다. 나머지 설정은 그대로 남는다
```

`--remove-secrets=WM_EMBED_API_KEY`가 이 단계의 핵심입니다. 9-5 ④에서 서비스에 `WM_EMBED_API_KEY`를 Secret Manager의 값으로 걸어 두었습니다.
이 줄을 빼고 이미지만 바꾸면 그 설정이 남아서, 삽입에는 여전히 키가 필요하고 화면에는 키 칸이 나타납니다(12-1의 둘째 표). 키 없이 열려면 설정을 떼야 합니다.
두 가지를 한 명령으로 함께 합니다. 옛 이미지(v5 이하)인 채로 키 설정만 떼면 삽입이 503으로 닫히기 때문입니다.

배포가 끝나면 `$URL/embed`가 워터마크 넣기 화면이고, 누구나 키 없이 넣을 수 있습니다.

#### ② Secret Manager의 `wm-embed-api-key`를 둘지 지울지

①은 서비스가 그 비밀을 쓰지 않게 할 뿐, 비밀 자체는 Secret Manager에 남겨 둡니다. 둘 중 하나를 고릅니다.

| 고르는 것 | 명령 | 언제 |
|---|---|---|
| 그대로 둔다 | 없음 | 나중에 다시 키를 걸 수도 있을 때. 쓰지 않는 비밀이 하나 남는다(9-10의 무료 한도 안) |
| 지운다 | `gcloud secrets delete wm-embed-api-key` | 다시 걸 생각이 없을 때. 지우면 되돌릴 수 없고, 다시 걸려면 9-5 ①로 새로 만든다 |

`wm-secret-key`는 지우지 않습니다. 서비스가 계속 씁니다.

다시 키를 걸려면 이렇게 합니다. 걸고 나면 화면에 키 칸이 나타납니다.

```bash
gcloud run services update $SERVICE --region=$REGION \
  --update-secrets=WM_EMBED_API_KEY=wm-embed-api-key:1          # 삽입에 다시 키를 건다 (1은 비밀의 버전. 9-9로 바꿨다면 그 번호)
```

#### ③ 하루 상한은 따로 설정하지 않아도 된다

이 문서의 명령 가운데 서비스에 `WM_DAILY_UPLOAD_LIMIT`나 `WM_DAILY_EMBED_LIMIT`를 넣는 것은 없습니다. 그래서 새 이미지가 뜨면 두 상한이 코드의 기본값(10건씩)으로 바뀝니다.
직접 넣어 둔 값이 있는지는 이렇게 봅니다. 값이 있으면 그 값이 기본값을 이깁니다.

```bash
gcloud run services describe $SERVICE --region=$REGION --format=yaml | grep -A1 -E "WM_DAILY_(UPLOAD|EMBED)_LIMIT"   # 아무것도 안 나오면 기본값(10건씩)을 쓴다
gcloud run services update $SERVICE --region=$REGION --remove-env-vars=WM_DAILY_UPLOAD_LIMIT                         # 넣어 둔 값이 있었다면 지워 기본값으로 돌린다
```

상한을 바꾸고 싶을 때는 환경 변수로 줍니다.

```bash
gcloud run services update $SERVICE --region=$REGION \
  --update-env-vars=WM_DAILY_EMBED_LIMIT=30,WM_DAILY_UPLOAD_LIMIT=30   # 예: 둘 다 하루 30건으로 (새 리비전이 뜬다)
```

삽입의 계수기는 Firestore의 같은 `usage` 컬렉션에 `embeds-<날짜>` 문서로 생깁니다. 새로 줄 권한은 없고(8-4 ④의 `datastore.user`), 지난 날짜의 문서는 9-5 ③의 자동 삭제가 함께 지웁니다.

#### ④ (선택) 거절 지표에 삽입 상한 넣기

삽입의 하루 상한에 걸린 요청은 로그에 `embed_quota_exhausted`로 남습니다. 9-7의 지표 `wm_denied`는 이 사건을 세지 않습니다. 세게 하려면 필터를 바꿉니다.

```bash
gcloud logging metrics update wm_denied \
  --log-filter='jsonPayload.event=~"^(embed_denied|push_denied|rate_limited|embed_quota_exhausted)$"'   # 삽입 상한에 걸린 요청도 세게 한다
```

상한이 10건이라 매일 걸릴 수 있습니다. 넣으면 "거절된 요청" 알림(9-7)이 그만큼 자주 올 수 있으니, 알림이 필요할 때만 합니다.

### 12-6. 확인

먼저 명령으로 확인합니다.

```bash
curl -s $URL/v1/site-config                                                              # "embed":"open" 과 "embed_daily_limit":10 이 있어야 한다
python3 scripts/security_check.py $URL                                                   # 삽입이 키 없이 열려 있고 하루 상한이 걸려 있는지 본다 (상한을 쓰지 않는다)
curl -s -o /dev/null -D - $URL/embed | grep -i -E "^HTTP|content-security-policy"        # 200이고 정책이 붙어 있어야 한다
bash scripts/smoke_test.sh $URL                                                          # 키 없이 삽입 → 검출. 6번째 줄에서 "워터마크 넣기 화면이 나옴" (삽입 1건을 쓴다)
```

**확인 명령도 하루 상한을 씁니다.** 상한이 10건씩이라 확인을 몰아서 하면 그날 몫을 다 쓸 수 있습니다.

| 명령 | 삽입 | 업로드 주소 |
|---|---|---|
| `scripts/smoke_test.sh` | 1건 | 쓰지 않음 |
| `scripts/security_check.py` (옵션 없이) | 쓰지 않음 | 쓰지 않음 |
| `scripts/security_check.py --storage` | 쓰지 않음 | 2건 |
| `scripts/upload_flow_test.py` | 1건 | 3건 |
| 넣기 화면에서 한 번 넣기 | 1건 | 쓰지 않음 |
| 확인 화면에서 한 번 검사 | 쓰지 않음 | 1건 |

다 썼으면 한국 시간 오전 9시(UTC 자정)까지 기다리거나, 12-5 ③의 명령으로 상한을 잠시 올렸다가 되돌립니다.
9-6, 10-7, 11-8의 확인 명령에 적힌 `API_KEY=$API_KEY`는 키를 뗀 뒤에는 필요 없습니다. 붙어 있어도 서버가 무시합니다.

그다음 브라우저에서 확인합니다. 화면의 모양과 실제 브라우저에서의 동작은 이 문서를 쓰면서 확인하지 못한 부분이라(12-10), 여기서 처음 보게 됩니다.

1. `$URL`을 열고 위쪽 메뉴의 "워터마크 넣기"를 누른다. 넣기 화면이 나오고, API 키 칸은 없고, 버튼 아래에 "하루 10번까지"가 적혀 있다.
2. 아무것도 넣지 않고 "워터마크 넣기"를 누른다. 보내지 않고 파일 칸 아래에 안내가 나온다.
3. `samples/sample.jpg`를 고르고 숫자 1234를 넣고 누른다. 넣기 전과 뒤의 이미지가 나란히 나오고 "PNG로 내려받기"가 보인다.
4. 내려받은 `sample-watermarked.png`를 확인 화면(`$URL`)에 올린다. "검출되었습니다"와 담긴 숫자 1234가 나온다.
5. 개발자 도구(F12)의 콘솔에 빨간 줄(CSP 위반)이 없는지 본다.
6. 창을 좁혀 보고, 시스템을 다크 모드로 바꿔 본다. Tab 키만으로 파일 선택부터 내려받기까지 갈 수 있는지도 본다.
7. (그날 몫을 다 써도 괜찮을 때) 상한을 넘겨 본다. 넣기 화면은 "오늘 워터마크를 넣을 수 있는 횟수를 다 썼습니다"를, 확인 화면은 "오늘 받을 수 있는 업로드 수를 넘었습니다"를 보여 준다.

막히면 이렇게 좁혀 갑니다.

| 증상 | 볼 곳 |
|---|---|
| `/embed`가 404 | 옛 이미지(v5 이하)가 떠 있다. 10-7의 표에 있는 명령으로 이미지가 v6인지 본다. 9-8로 나눈 워커 서비스라면 화면이 없는 것이 정상이다 |
| 화면에 API 키 칸이 보인다. `smoke_test.sh`가 삽입에서 401 | `/v1/site-config`의 `embed`가 `"key"`다. 서비스에 `WM_EMBED_API_KEY` 설정이 남아 있다. 12-5 ①의 `--remove-secrets`를 실행한다 |
| 삽입이 503 | 옛 이미지(v5 이하)에서 키 설정만 뗐다. v6 이미지를 배포한다(12-5 ①) |
| "오늘 워터마크를 넣을 수 있는 횟수를 다 썼습니다" | 삽입의 하루 상한. 한국 시간 오전 9시에 풀린다. 12-5 ③ |
| 확인 화면에서 "오늘 받을 수 있는 업로드 수를 넘었습니다" | 업로드 주소의 하루 상한(10건). 위와 같다 |
| "요청이 너무 많습니다" | 주소별 분당 제한(30번). 조금 뒤 다시 시도한다 |
| 삽입이 500 ("서버에 문제가 생겼습니다") | 삽입의 계수기를 Firestore에 쓰지 못했을 수 있다. 서비스 로그와 8-4 ④의 `datastore.user` (9-6의 `/v1/uploads`가 500일 때와 같다) |
| 버튼을 눌러도 반응이 없음 | `$URL/static/embed.js`와 `embed-logic.mjs`가 200이고 `content-type`이 `text/javascript`인지, 콘솔의 오류 |

### 12-7. 화면을 고치려면

| 파일 | 맡은 일 |
|---|---|
| `embed.html` | 넣기 화면의 뼈대와 고정 문구. 키 칸과 키에 대한 도움말(`key-only`), 열린 서버용 도움말(`open-only`), 상한 안내는 숨긴 채로 두고 스크립트가 서버 설정을 보고 꺼낸다 |
| `embed.css` | 넣기 화면에만 있는 모양(입력 칸, 나란히 놓은 두 이미지). 색과 공통 모양은 `app.css`에서 온다 |
| `embed.js` | 누르고 끌어다 놓는 일을 받아 화면을 바꾼다 |
| `embed-logic.mjs` | 숫자와 키를 살피는 일, `/v1/embed`를 부르는 일, 오류 문구, 상한 안내 문장. 화면 요소를 만지지 않아서 `node`로 테스트할 수 있다 |

10-8의 세 가지(페이지 안에 스크립트를 쓰지 않기, 바깥 주소에서 가져오지 않기, 바깥 글자는 `textContent`로만)에 하나가 더해집니다.

- 키를 변수에 오래 들고 있거나, 저장소나 주소나 로그(`console.log`)에 남기지 않습니다. 테스트(`tests/js/embed.test.mjs`, `tests/test_embed_site.py`)가 저장소와 주소는 확인하지만 전부를 잡아 주지는 못합니다.

### 12-8. 비용이 생기는 지점

| 무엇이 | 어떻게 |
|---|---|
| 화면 파일 | Cloud Run 요청으로 나간다. 처음 열 때 화면과 파일 여섯 개(새 파일 세 개와, 확인 화면과 함께 쓰는 `app.css`, `logic.mjs`, `favicon.svg`) |
| 삽입 | 요청 한 번에 Cloud Run 요청 1번. 삽입은 검출보다 CPU를 오래 쓰고, 응답으로 PNG(수백 KB에서 수 MB)가 나간다 |
| 삽입의 계수기 | 업로드 흐름이 켜진 서버에서 삽입 한 번에 Firestore 읽기 1번, 쓰기 1번(8-6의 한도를 함께 쓴다). 상한을 넘긴 요청은 읽기 1번 |

삽입이 키 없이 열려 있으므로 모르는 사람도 삽입을 부를 수 있습니다. 실제로 계산을 돌리는 삽입은 하루 10건에서 멈춥니다.
그 뒤의 요청과 거절되는 요청도 Cloud Run 요청으로는 셉니다. 그쪽은 주소별 분당 제한과 `--max-instances=2`, 4-3의 예산 알림이 막습니다(9-10).
업로드 주소의 상한이 500건에서 10건으로 줄어서, 버킷과 Pub/Sub, 검출에 드는 하루 사용량의 상한도 그만큼 줄었습니다.

### 12-9. 정리

6단계에서 바꾼 것만 되돌리는 명령입니다.

```bash
gcloud run revisions list --service=$SERVICE --region=$REGION              # 리비전 목록에서 이전 단계 리비전의 이름을 본다
gcloud run services update-traffic $SERVICE --region=$REGION \
  --to-revisions=<이전 단계 리비전 이름>=100                                 # 요청을 이전 리비전으로 되돌린다
```

리비전은 이미지와 설정을 함께 담고 있습니다. 그래서 이전 리비전으로 되돌리면 넣기 화면이 사라지고(`/embed`는 404), 삽입에 다시 키가 필요해지고, 업로드 주소의 상한도 500건으로 돌아갑니다.
다만 12-5 ②에서 비밀을 지웠다면 이전 리비전이 읽을 비밀이 없어집니다. 그때 이전 리비전이 제대로 뜨는지는 확인하지 못했습니다. 되돌릴 수도 있게 하려면 비밀을 남겨 둡니다.

다시 6단계로 돌아오려면 `gcloud run services update-traffic $SERVICE --region=$REGION --to-latest`를 실행합니다.
이전 리비전의 이미지를 지웠다면 그 리비전으로는 되돌릴 수 없습니다.

### 12-10. 확인한 것과 못 한 것

2026년 12월 17일, 리눅스 컨테이너(파이썬 3.13, node 22)에서 확인했습니다. 아래 숫자는 키를 선택 사항으로 바꾸고 하루 상한을 넣은 뒤의 것입니다.

**직접 돌려 확인한 것**

- 자동 테스트. 전체 293개를 `c2pa-python`까지 설치한 환경에서 `python -m pytest`로 돌려 280개 통과에 13개 건너뜀입니다(건너뛴 13개는 에뮬레이터가 필요한 것).
- 화면 동작 테스트 57개(`tests/js/`) 통과. 가짜 서버를 끼워, 요청의 모양(경로, 폼 필드, 키는 헤더에만, 키가 없으면 헤더도 없음), 401·429·422·400·500과 연결 실패 때의 문구와 어느 칸의 잘못인지, 하루 상한을 다 썼을 때 서버의 안내를 그대로 보여 주는 것, 취소, 숫자와 키를 살피는 규칙, 상한 안내 문장, 결과 파일 이름을 확인했습니다.
- 서버 쪽 약속(자동 테스트). 키가 없으면 로컬과 Cloud Run 위 모두에서 삽입이 열리는 것, 키를 주면 401로 잠기는 것, 삽입이 하루 상한에서 멈추고(기본 10건, 11번째가 429와 `Retry-After`) 모든 주소를 합쳐 세는 것, 틀린 키와 읽을 수 없는 파일과 너무 작은 이미지와 범위를 벗어난 숫자는 상한에 세지 않는 것, 삽입과 업로드를 따로 세는 것, 검출은 삽입 상한과 무관한 것, 업로드 주소가 기본 10건에서 멈추는 것, `/v1/site-config`의 `embed`와 `embed_daily_limit`가 실제 동작과 맞는 것, 화면 파일에 키가 없고 키 칸과 도움말이 숨겨진 채로 나가는 것.
- 확인 화면이 업로드 상한에 걸렸을 때. 4단계의 테스트(`tests/js/logic.test.mjs`의 "업로드 주소를 받지 못하면…")가 서버의 안내를 그대로 보여 주고 버킷에도 직접 검사에도 가지 않는 것을 확인합니다. 이 테스트는 고치지 않았고 통과합니다.
- 키 없이 띄운 로컬 서버(기본 설정). `/v1/site-config`가 `"embed":"open"`, `"embed_daily_limit":10`을 돌려주고, `smoke_test.sh`가 키 없이 6번째 줄까지 통과했습니다. 삽입을 이어서 불러 10번째까지 200, 11번째가 429(`Retry-After`와 "하루 10번" 안내)였습니다. 그 뒤에도 이미지가 아닌 파일은 400, 검출은 200이었고, `security_check.py`는 통과, `smoke_test.sh`는 삽입에서 429로 멈췄습니다(상한을 다 쓴 날의 정상 동작).
- 키 없이 띄운 서버에 화면을 붙여 보기. 하루 상한을 3건으로 낮춘 로컬 서버에 가상 브라우저(jsdom)로 `embed.html`과 `embed.js`를 그대로 올렸습니다. 키 칸이 숨겨지고 "하루 3번까지"가 보이는 것, 너무 작은 이미지가 거절되고 상한에 세지 않는 것, 키 헤더 없이 세 번 넣어지는 것, 네 번째에 폼으로 돌아와 서버의 안내가 나오는 것을 확인했습니다. 이 확인에서 너무 작은 이미지가 상한에 세이는 문제를 찾아 고치고 테스트를 더했습니다.
- 키를 건 로컬 서버. 가상 브라우저로 빈 채로 누르기, 형식이 다른 파일, 범위를 벗어난 숫자, 틀린 키(폼으로 돌아오고 파일과 숫자가 남음), 맞는 키(결과 화면, 내려받기 주소와 파일 이름), 다른 이미지에 넣기, 넣는 중 취소, 서버가 거절한 작은 이미지, 저장소와 쿠키와 주소에 키가 남지 않는 것을 다시 확인했습니다. 화면이 설정을 받지 못한 채 키를 건 서버에 보내면 401을 받고 키 칸이 나타나, 키를 넣고 다시 보내면 넣어지는 것도 확인했습니다. `security_check.py`는 키 없는 요청과 틀린 키가 401, 맞는 키가 200으로 통과했고, 서버 로그에 시험용 키는 한 번도 찍히지 않았습니다.
- 넣은 이미지의 검출. 화면의 논리(`embed-logic.mjs`, `logic.mjs`)를 `node`로 그대로 실행해 로컬 서버에 붙이니, 넣은 파일은 "검출되었습니다"(48/48, 담긴 숫자 1234), 원본은 "찾지 못했습니다"(23/48)였습니다.
- `--remove-secrets` 옵션. `gcloud run deploy --help`(Google Cloud SDK 570.0.0)에 있는 것을 확인했습니다. 실행해 보지는 못했습니다.

가상 브라우저 확인은 한 번 돌려 본 것이고 저장소의 테스트에는 넣지 않았습니다(패키지 설치가 필요해서). jsdom은 화면을 그리지 않으므로 모양은 확인하지 못합니다.

**못 한 것**

- **실제 브라우저에서 화면을 열어 보지 못했습니다.** 작업 환경에 브라우저가 없었습니다. 그래서 화면의 모양(배치, 색, 다크 모드, 좁은 화면), 붙여 넣기, 미리 보기, 내려받기가 실제로 파일로 저장되는지, Tab 키 이동과 화면 낭독기, 브라우저가 CSP를 실제로 적용했을 때 막히는 것이 없는지는 눈으로 확인하지 못했습니다. 12-6의 브라우저 확인 목록이 이 부분을 처음 확인하는 자리입니다.
- 실제 GCP. 12-5의 명령은 실행해 보지 못했습니다. 실제 서비스에 `WM_DAILY_UPLOAD_LIMIT`가 따로 설정돼 있지 않다는 것도 이 문서의 명령을 근거로 한 것이고, 서비스를 직접 조회하지는 못했습니다(12-5 ③의 첫 명령으로 확인합니다).
- 삽입의 계수기를 Firestore에 붙여 보지 못했습니다. 에뮬레이터를 띄우지 않아서 13개가 건너뛰어졌고, 그 안에 Firestore 계수기의 테스트가 있습니다. 삽입은 업로드 주소와 같은 계수기 코드에 이름만 `embeds`로 바꿔 씁니다.
- 컨테이너 이미지. 이번에는 빌드하지 않았습니다. 새 파일은 `app/static/`에 있어 4단계와 같은 길로 이미지에 들어갑니다(그 길은 4단계의 테스트가 확인합니다).
- 접근성 자동 검사 도구로 점검하지 못했습니다.

### 12-11. 알려진 한계

- 누구나 이 서비스의 워터마크를 넣을 수 있습니다. "검출됨"은 누가 넣었는지를 말해 주지 않습니다(12-1). 넣는 사람을 가리려면 `WM_EMBED_API_KEY`를 다시 걸거나 12-1의 ③을 골라야 합니다.
- 하루 상한은 모든 방문자가 함께 씁니다. 한 사람이 10건을 다 쓰면 다른 사람은 한국 시간 오전 9시까지 넣지 못합니다. 누가 썼는지 구분하지 않습니다.
- 확인 화면도 하루 10번까지입니다. 업로드 주소의 상한을 넘으면 화면은 안내를 보여 주고 멈추고, 직접 검사로 넘어가지 않습니다(12-3). 주소만 받고 올리지 않은 요청도 한 건을 씁니다.
- 확인용 스크립트도 상한을 씁니다(12-6의 표).
- 업로드 흐름이 꺼진 서버에서는 삽입의 상한을 프로세스의 메모리에 셉니다. 서버를 다시 띄우면 0부터 다시 세고, 프로세스가 여럿이면 각자 셉니다. 실제 서비스는 Firestore에 세므로 해당하지 않습니다.
- 하루 상한을 넘긴 삽입 요청은 `wm_denied` 지표에 세지 않습니다(12-5 ④).
- 삽입은 업로드 흐름(8장)을 타지 않고 서버로 직접 보냅니다. 그래서 큰 이미지는 넣는 동안 화면이 기다리고, 결과가 돌아오기 전에 창을 닫으면 처음부터 다시 해야 합니다. 그렇게 닫은 요청도 서버가 넣기를 시작했다면 한 건으로 셉니다.
- 결과는 서버에 남지 않습니다. 화면을 닫기 전에 내려받지 않으면 다시 넣어야 합니다.
- 원본에 C2PA 정보가 있었더라도 결과 PNG에는 남지 않습니다(11-1). 화면은 이것을 따로 알려 주지 않습니다.
- 넣기 전과 뒤의 이미지는 눈으로는 거의 같습니다. 나란히 보여 주는 것은 "달라 보이지 않는다"를 보여 주려는 것이고, 차이를 그려 주는 기능은 없습니다.
- 워터마크가 든 이미지에 다시 넣으면 나중에 넣은 숫자가 읽힙니다(1111을 넣은 이미지에 2222를 다시 넣어 확인). 화면이 미리 검출해 경고하지는 않습니다.
- 화면의 문구는 한국어뿐입니다.

키를 건 서버(`WM_EMBED_API_KEY`를 설정했을 때)에만 해당하는 한계도 있습니다.

- 키는 한 개를 모두가 함께 씁니다. 누가 넣었는지 구분하지 못하고, 한 사람의 권한만 거둘 수 없습니다. 거두려면 키를 바꿉니다(9-9).
- 브라우저의 비밀번호 관리 기능이 키를 저장하겠냐고 물을 수 있습니다. 화면은 저장하지 말라고 표시해 두었지만(`autocomplete="off"`) 브라우저가 따르지 않을 수 있습니다. 함께 쓰는 컴퓨터에서는 저장하지 않습니다.
- 키는 화면이 열려 있는 동안 입력 칸에 남아 있습니다. 같은 브라우저에 깔린 확장 프로그램은 화면의 입력 칸을 읽을 수 있습니다.

### 12-12. 참고

- Cloud Run 서비스에서 비밀 설정을 넣고 빼는 옵션(`--update-secrets`, `--remove-secrets`)
  https://cloud.google.com/sdk/gcloud/reference/run/deploy
- 입력 칸의 `autocomplete` 속성. 요즘 브라우저는 `off`여도 비밀번호 관리 기능이 저장하겠냐고 물을 수 있다는 설명이 있다
  https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Attributes/autocomplete
- CSP의 `form-action`
  https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/form-action
