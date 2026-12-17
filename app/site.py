"""4단계: 사용자 화면.

    GET /                이미지를 올리고 결과를 보는 화면 (app/static/index.html)
    GET /embed           6단계: 이미지에 워터마크를 넣어 내려받는 화면 (app/static/embed.html)
    GET /static/...      화면이 쓰는 파일 (스타일, 스크립트, 아이콘)
    GET /v1/site-config  화면이 알아야 하는 한도. 비밀은 없다

화면은 따로 빌드하지 않는 정적 파일이다. API와 같은 서비스, 같은 주소에서 나가므로
화면이 API를 부를 때 CORS 설정이 필요 없다. (버킷에 직접 올리는 요청만 다른 주소로 간다. README 10-3)
"""
from __future__ import annotations

import mimetypes
from collections.abc import Callable
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .upload_flow import CONTENT_TYPES
from .watermark import MIN_SIDE

STATIC_DIR = Path(__file__).resolve().parent / "static"

# 브라우저는 형식이 자바스크립트로 온 파일만 모듈로 실행한다. 운영체제의 형식 표에 기대지 않고 못 박아 둔다.
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/javascript", ".js")


def content_security_policy(settings: Settings) -> str:
    """화면이 무엇을 불러오고 어디로 요청을 보낼 수 있는지 브라우저에 알려 주는 허용 목록.

    기본은 "아무것도 안 됨"이고 필요한 것만 연다. 페이지 안에 누가 스크립트를 끼워 넣어도
    우리 서버에서 온 파일이 아니면 실행되지 않고, 올린 이미지를 다른 곳으로 보낼 수도 없다.
    """
    connect = ["'self'"]
    if settings.upload_flow_enabled:
        connect.append(settings.upload_origin)  # 버킷에 직접 올리는 PUT 요청이 가는 곳
    return "; ".join(
        [
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self'",
            "img-src 'self' blob:",  # blob: 은 고른 파일의 미리 보기. 브라우저 안에서만 만들어지는 주소다
            f"connect-src {' '.join(connect)}",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'none'",  # 다른 사이트가 이 화면을 자기 페이지 안에 넣지 못한다
        ]
    )


class PageHeadersMiddleware:
    """화면과 그 파일의 응답에 보안 헤더를 붙인다.

    API 응답에는 붙이지 않는다. `/docs`(Swagger UI)는 바깥 CDN의 스크립트를 쓰기 때문에 같은 정책을 걸면 깨진다.
    """

    def __init__(self, app, settings: Settings):
        self.app = app
        self.headers = [
            (b"content-security-policy", content_security_policy(settings).encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"no-referrer"),
            (b"x-frame-options", b"DENY"),
            # 배포하면 바로 새 화면이 보이게, 쓸 때마다 "바뀌었는지" 서버에 묻게 한다(안 바뀌었으면 304).
            (b"cache-control", b"no-cache"),
        ]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not _is_page_path(scope["path"]):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                names = {name for name, _ in self.headers}
                kept = [(name, value) for name, value in message.get("headers", []) if name.lower() not in names]
                message = {**message, "headers": kept + self.headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _is_page_path(path: str) -> bool:
    return path in ("/", "/embed") or path.startswith("/static/")


EMBED_NEEDS_KEY = "key"  # 삽입에 API 키가 필요하다 (실제 서비스)
EMBED_OPEN = "open"  # 키 없이 삽입할 수 있다 (로컬에서 WM_EMBED_API_KEY 없이 띄웠을 때)
EMBED_OFF = "off"  # 삽입이 꺼져 있다 (Cloud Run인데 WM_EMBED_API_KEY가 없을 때. 요청하면 503)


def embed_mode(settings: Settings) -> str:
    """삽입(/v1/embed)이 어떻게 열려 있는지. 넣기 화면이 키 칸을 보여 줄지 정하는 데 쓴다.

    app/main.py의 require_embed_key와 같은 규칙이다. 둘이 어긋나지 않는지는 tests/test_embed_site.py가 본다.
    키가 "있는지"만 알려 준다. 키가 필요하다는 사실은 키 없이 삽입을 불러 보면 누구나 아는 것이라 비밀이 아니다.
    """
    if settings.embed_api_key:
        return EMBED_NEEDS_KEY
    return EMBED_OFF if settings.on_cloud_run else EMBED_OPEN


def add_site(app: FastAPI, settings: Settings, *, limit_reads: Callable[..., None]) -> None:
    """앱에 화면을 붙인다. 바깥에서 부르는 역할(all, api)일 때만 부른다."""
    app.add_middleware(PageHeadersMiddleware, settings=settings)

    @app.get("/", include_in_schema=False)
    def front_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/embed", include_in_schema=False)
    def embed_page() -> FileResponse:
        # 화면 파일에 API 키는 없다. 키는 사용자가 화면의 칸에 직접 넣고, 삽입 요청의 헤더로만 온다.
        return FileResponse(STATIC_DIR / "embed.html", media_type="text/html; charset=utf-8")

    @app.get("/v1/site-config", dependencies=[Depends(limit_reads)])
    def site_config() -> dict:
        """화면이 파일을 올리기 전에 미리 걸러 낼 수 있도록 한도를 알려 준다.

        누구나 볼 수 있는 응답이다. 키나 버킷 이름처럼 화면에 필요 없는 값은 넣지 않는다.
        """
        return {
            "upload_flow": settings.upload_flow_enabled,
            "max_upload_bytes": settings.max_upload_bytes,
            "max_pixels": settings.max_pixels,
            "min_side": MIN_SIDE,
            "content_types": list(CONTENT_TYPES),
            "job_retention_days": settings.job_retention_days,
            "embed": embed_mode(settings),  # 6단계: 넣기 화면이 키 칸을 보여 줄지 (key, open, off)
        }

    # 폴더 밖의 파일(../)은 StaticFiles가 내주지 않는다.
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
