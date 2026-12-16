# 워터마크 검출 실습 1단계: 검출 API

이미지에 보이지 않는 워터마크를 넣고, 올라온 이미지에 그 워터마크가 있는지 판정하는 작은 API 서버입니다.
로컬에서 돌려 본 뒤 컨테이너로 만들어 Cloud Run에 올리는 것까지가 1단계입니다.

- 2단계(업로드 흐름), 3단계(보안과 운영), 4단계(공격 실험)는 이 API를 그대로 쓰면서 주변을 붙여 나갑니다.
- 텍스트 워터마크는 넣지 않았습니다. 공개 도구(MarkLLM 등)는 언어 모델을 함께 띄워야 해서 CPU 컨테이너에는 무겁습니다. GPU를 켜는 4단계에서 다루는 편이 맞습니다.

## 단계와 태그

각 단계가 끝난 커밋에 `stage-N` 태그를 답니다. 태그 목록만 보면 어디까지 진행됐는지 알 수 있습니다.

| 태그 | 단계 |
|---|---|
| `stage-1` | 검출 API |
| `stage-2` | 업로드 흐름 (예정) |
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
│   └── config.py      환경 변수 설정
├── tests/             자동 테스트 34개
├── scripts/smoke_test.sh   떠 있는 서버에 실제 요청을 보내 확인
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
python -m pytest                           # 테스트 34개를 돌린다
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
