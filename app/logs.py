"""3단계: 로그를 Cloud Logging이 알아보는 모양으로 내보낸다.

Cloud Run은 컨테이너가 표준 출력에 쓴 줄을 Cloud Logging으로 모은다. 그 줄이 JSON이면 필드를 알아본다.

    severity                       로그 수준 (INFO, WARNING, ERROR). 콘솔에서 색과 필터로 쓰인다
    message                        본문
    logging.googleapis.com/trace   같은 요청에서 나온 로그를 Cloud Run의 요청 로그와 한데 묶는다
    그 밖의 필드                    jsonPayload.<이름>으로 들어가 필터와 "로그 기반 지표"에 쓸 수 있다

보안과 관련된 일(인증 실패, 호출 제한 등)은 `event` 필드에 이름을 붙여 남긴다.
그러면 `jsonPayload.event="push_denied"` 같은 필터 하나로 세고 알림을 걸 수 있다(README 9-7).
"""
from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar

_trace: ContextVar[str | None] = ContextVar("wm_trace", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + self.formatException(record.exc_info)
        entry = {"severity": record.levelname, "message": message, "logger": record.name}
        entry.update(getattr(record, "fields", None) or {})
        trace = _trace.get()
        if trace:
            entry["logging.googleapis.com/trace"] = trace
        return json.dumps(entry, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """로컬에서 읽기 좋은 한 줄. 필드는 뒤에 `이름=값`으로 붙인다."""

    def __init__(self):
        super().__init__("%(levelname)s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        fields = getattr(record, "fields", None)
        if fields:
            line += " " + " ".join(f"{name}={value}" for name, value in fields.items())
        return line


def configure_logging(log_format: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if log_format == "json" else TextFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


def log_event(logger: logging.Logger, level: int, event: str, message: str, **fields) -> None:
    """이름 붙은 사건을 남긴다. `fields`에는 비밀값(키, 토큰)을 넣지 않는다."""
    logger.log(level, message, extra={"fields": {"event": event, **fields}})


class TraceMiddleware:
    """요청의 추적 ID를 기억해 두었다가, 그 요청을 처리하며 남긴 로그에 붙인다.

    Cloud Run은 들어오는 요청마다 `X-Cloud-Trace-Context: <추적 ID>/<구간 ID>;o=1` 헤더를 붙여 준다.
    로그에 `projects/<프로젝트>/traces/<추적 ID>`를 적으면 콘솔이 같은 요청의 로그를 묶어 보여 준다.
    """

    def __init__(self, app, project_id: str):
        self.app = app
        self.project_id = project_id

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.project_id:
            await self.app(scope, receive, send)
            return
        header = dict(scope["headers"]).get(b"x-cloud-trace-context", b"").decode("latin-1")
        trace_id = header.split("/", 1)[0].strip()
        # 추적 ID는 16진수 32자다. 그 모양이 아니면(누가 지어낸 값이면) 로그에 옮겨 적지 않는다.
        valid = len(trace_id) == 32 and all(c in "0123456789abcdefABCDEF" for c in trace_id)
        token = _trace.set(f"projects/{self.project_id}/traces/{trace_id}" if valid else None)
        try:
            await self.app(scope, receive, send)
        finally:
            _trace.reset(token)
