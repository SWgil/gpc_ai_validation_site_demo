"""3단계 구조화 로그: Cloud Logging이 알아보는 JSON 한 줄로 나가는지."""
import json
import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.logs import JsonFormatter, TextFormatter, TraceMiddleware, log_event

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"


class Capture(logging.Handler):
    def __init__(self, formatter: logging.Formatter):
        super().__init__()
        self.setFormatter(formatter)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def make_logger(formatter: logging.Formatter) -> tuple[logging.Logger, Capture]:
    capture = Capture(formatter)
    logger = logging.Logger("watermark.test")  # 다른 테스트와 섞이지 않게 따로 만든 로거
    logger.addHandler(capture)
    return logger, capture


def test_json_log_line_carries_severity_and_message():
    logger, capture = make_logger(JsonFormatter())

    logger.warning("작업 %s: %s", "abc", "done")

    assert json.loads(capture.lines[0]) == {"severity": "WARNING", "message": "작업 abc: done", "logger": "watermark.test"}


def test_event_fields_become_top_level_json_fields():
    logger, capture = make_logger(JsonFormatter())

    log_event(logger, logging.WARNING, "rate_limited", "거절", client_ip="203.0.113.7", kind="write")

    entry = json.loads(capture.lines[0])
    assert entry["event"] == "rate_limited"
    assert entry["client_ip"] == "203.0.113.7"
    assert entry["kind"] == "write"
    assert entry["severity"] == "WARNING"


def test_json_log_keeps_korean_text_readable():
    logger, capture = make_logger(JsonFormatter())

    logger.info("검출 끝")

    assert "검출 끝" in capture.lines[0]  # \\uXXXX로 바뀌지 않는다


def test_exception_is_included_in_the_message():
    logger, capture = make_logger(JsonFormatter())

    try:
        raise RuntimeError("저장소 장애")
    except RuntimeError:
        logger.exception("처리 실패")

    entry = json.loads(capture.lines[0])
    assert entry["severity"] == "ERROR"
    assert "처리 실패" in entry["message"] and "RuntimeError: 저장소 장애" in entry["message"]


def test_text_log_line_appends_fields():
    logger, capture = make_logger(TextFormatter())

    log_event(logger, logging.INFO, "job_finished", "작업 abc: done", job_id="abc")

    assert capture.lines[0] == "INFO watermark.test: 작업 abc: done event=job_finished job_id=abc"


def traced_app(project_id: str) -> tuple[TestClient, Capture]:
    logger, capture = make_logger(JsonFormatter())
    app = FastAPI()
    app.add_middleware(TraceMiddleware, project_id=project_id)

    @app.get("/work")
    def work() -> dict:  # `def` 경로는 별도 스레드에서 돈다. 추적 ID가 거기까지 따라가야 한다
        logger.info("일하는 중")
        return {}

    return TestClient(app), capture


def test_logs_written_during_a_request_carry_its_trace():
    client, capture = traced_app("wm-practice")

    client.get("/work", headers={"X-Cloud-Trace-Context": f"{TRACE_ID}/1234567890;o=1"})

    entry = json.loads(capture.lines[0])
    assert entry["logging.googleapis.com/trace"] == f"projects/wm-practice/traces/{TRACE_ID}"


def test_trace_does_not_leak_into_the_next_request():
    client, capture = traced_app("wm-practice")
    client.get("/work", headers={"X-Cloud-Trace-Context": f"{TRACE_ID}/1;o=1"})

    client.get("/work")

    assert "logging.googleapis.com/trace" not in json.loads(capture.lines[1])


def test_malformed_trace_header_is_not_copied_into_logs():
    client, capture = traced_app("wm-practice")

    client.get("/work", headers={"X-Cloud-Trace-Context": 'x", "severity": "CRITICAL/1'})

    assert "logging.googleapis.com/trace" not in json.loads(capture.lines[0])


def test_no_trace_field_without_a_project_id():
    client, capture = traced_app("")

    client.get("/work", headers={"X-Cloud-Trace-Context": f"{TRACE_ID}/1;o=1"})

    assert "logging.googleapis.com/trace" not in json.loads(capture.lines[0])
