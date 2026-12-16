# 워터마크 검출 실습 API 컨테이너
# 로컬 빌드: docker build -t watermark-api .
# 로컬 실행: docker run --rm -p 8080:8080 watermark-api

# 파이썬만 들어 있는 작은 데비안 이미지에서 시작한다.
FROM python:3.13-slim

# .pyc 파일을 만들지 않고, 로그를 버퍼에 쌓지 않고 바로 내보낸다(Cloud Logging에 바로 보이게).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# 패키지 목록만 먼저 복사해 설치한다. 코드만 고쳤을 때는 이 층이 캐시에서 재사용되어 빌드가 빨라진다.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir --no-deps blind-watermark==0.4.4

COPY app ./app

# root가 아닌 일반 사용자로 실행한다(컨테이너가 뚫려도 피해를 줄이는 기본 수칙).
RUN useradd --no-create-home --shell /usr/sbin/nologin appuser
USER appuser

# Cloud Run은 PORT 환경 변수로 "이 포트에서 들으라"고 알려 준다(기본 8080).
# 로컬에서도 같은 값으로 뜨도록 기본값을 둔다.
ENV PORT=8080
EXPOSE 8080

# exec로 띄워야 uvicorn이 종료 신호(SIGTERM)를 직접 받아, Cloud Run이 인스턴스를 내릴 때 깔끔히 끝난다.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
