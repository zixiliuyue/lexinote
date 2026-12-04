"""轻量 HTTP 服务与 REST API 层。

基于 Python 标准库 ThreadingHTTPServer 实现：
- 静态资源托管（static/），防目录穿越；
- 单词本 CRUD、检索筛选、复习打卡、导入导出；
- 在线查词聚合与跨设备 TTS 音频代理。
"""

import hashlib
import hmac
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
from typing import Any, Callable
import urllib.error
import urllib.parse

from backend.db import DuplicateWordError, VocabStore
from backend.lookup import LookupService, fetch_tts_audio


MAX_BODY_BYTES = 2 * 1024 * 1024  # 单次请求体上限 2MB，防止异常大包耗尽内存。
WORD_ITEM_RE = re.compile(r"^/api/words/(\d+)$")
WORD_REVIEW_RE = re.compile(r"^/api/words/(\d+)/review$")

TtsFetchFn = Callable[[str, str, float], bytes]


SESSION_COOKIE_NAME = "lexinote_session"


def _compute_session_token(access_token: str) -> str:
    """根据访问口令派生 Cookie 会话签名，避免在浏览器 Cookie 中明文存储口令。"""
    return hmac.new(
        access_token.encode("utf-8"), b"lexinote-session-v1", hashlib.sha256
    ).hexdigest()


class VocabAppContext:
    """聚合服务依赖，方便在生产入口和集成测试中注入不同的存储与查词实现。"""

    def __init__(
        self,
        store: VocabStore,
        lookup_service: LookupService,
        static_dir: Path,
        tts_fetcher: TtsFetchFn = fetch_tts_audio,
        tts_timeout_sec: float = 5.0,
        access_token: str = "",
    ):
        self.store = store
        self.lookup_service = lookup_service
        self.static_dir = static_dir.resolve()
        self.tts_fetcher = tts_fetcher
        self.tts_timeout_sec = tts_timeout_sec
        self.access_token = access_token.strip()
        self.session_token = (
            _compute_session_token(self.access_token) if self.access_token else ""
        )


def make_handler(ctx: VocabAppContext) -> type[BaseHTTPRequestHandler]:
    """生成绑定应用上下文的请求处理器类。"""

    class VocabRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # 保留标准访问日志格式，便于在后台运行时追踪请求与错误码。
            super().log_message(format, *args)

        def _send_bytes(
            self,
            status: int,
            content_type: str,
            body: bytes,
            extra_headers: dict[str, str] | None = None,
            send_body: bool = True,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if send_body and body:
                self.wfile.write(body)

        def _send_json(
            self,
            status: int,
            payload: dict[str, Any],
            extra_headers: dict[str, str] | None = None,
            send_body: bool = True,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                status,
                "application/json; charset=utf-8",
                body,
                extra_headers=extra_headers,
                send_body=send_body,
            )

        def _send_ok(
            self,
            data: Any,
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
            send_body: bool = True,
        ) -> None:
            self._send_json(
                status,
                {"ok": True, "data": data},
                extra_headers=extra_headers,
                send_body=send_body,
            )

        def _is_authenticated(self) -> bool:
            """未配置 access_token 时默认免登录；配置后支持 Cookie 或请求头鉴权。"""
            if not ctx.access_token:
                return True

            auth_header = self.headers.get("Authorization", "").strip()
            if auth_header.lower().startswith("bearer "):
                token = auth_header[7:].strip()
                if hmac.compare_digest(token, ctx.access_token):
                    return True

            header_token = self.headers.get("X-Access-Token", "").strip()
            if header_token and hmac.compare_digest(header_token, ctx.access_token):
                return True

            raw_cookie = self.headers.get("Cookie", "")
            if raw_cookie:
                cookie = SimpleCookie()
                try:
                    cookie.load(raw_cookie)
                except Exception:
                    return False
                morsel = cookie.get(SESSION_COOKIE_NAME)
                if morsel and hmac.compare_digest(morsel.value, ctx.session_token):
                    return True

            return False

        def _require_auth(self) -> bool:
            if self._is_authenticated():
                return True
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "需要访问口令")
            return False

        def _send_error_json(
            self, status: int, message: str, extra: dict[str, Any] | None = None
        ) -> None:
            payload: dict[str, Any] = {"ok": False, "error": message}
            if extra:
                payload.update(extra)
            self._send_json(status, payload)

        def _read_json_body(self) -> Any:
            raw_len = self.headers.get("Content-Length", "0")
            try:
                content_length = int(raw_len)
            except ValueError as exc:
                raise ValueError("无效的 Content-Length") from exc

            if content_length <= 0:
                raise ValueError("请求体不能为空")
            if content_length > MAX_BODY_BYTES:
                raise ValueError("请求体超出 2MB 限制")

            raw_bytes = self.rfile.read(content_length)
            try:
                return json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("请求体不是合法的 JSON") from exc

        def _serve_static(self, rel_path: str, send_body: bool = True) -> None:
            clean_rel = rel_path.lstrip("/") or "index.html"
            target = (ctx.static_dir / clean_rel).resolve()
            # 防止通过 .. 进行路径穿越读取工作区以外的文件。
            if not target.is_relative_to(ctx.static_dir) or not target.is_file():
                self._send_error_json(HTTPStatus.NOT_FOUND, "静态资源不存在")
                return

            ctype, _ = mimetypes.guess_type(str(target))
            if not ctype:
                ctype = "application/octet-stream"
            if ctype.startswith("text/") or ctype in (
                "application/javascript",
                "application/json",
            ):
                ctype = f"{ctype}; charset=utf-8"

            self._send_bytes(
                HTTPStatus.OK, ctype, target.read_bytes(), send_body=send_body
            )

        def _handle_health(self, send_body: bool = True) -> None:
            payload: dict[str, Any] = {
                "status": "ok",
                "auth_required": bool(ctx.access_token),
            }
            if self._is_authenticated():
                payload["db_path"] = str(ctx.store.db_path)
            self._send_ok(payload, send_body=send_body)

        def do_HEAD(self) -> None:
            """支持监控探活或反向代理发起的 HEAD 请求，避免返回 501。"""
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/" or path == "/index.html":
                self._serve_static("index.html", send_body=False)
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/") :], send_body=False)
                return
            if path == "/api/health":
                self._handle_health(send_body=False)
                return
            self._send_bytes(HTTPStatus.NOT_FOUND, "application/json; charset=utf-8", b"", send_body=False)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/" or path == "/index.html":
                self._serve_static("index.html")
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/") :])
                return

            if path == "/api/health":
                self._handle_health()
                return

            if path == "/api/auth/status":
                self._send_ok(
                    {
                        "auth_required": bool(ctx.access_token),
                        "authenticated": self._is_authenticated(),
                    }
                )
                return

            if not self._require_auth():
                return

            if path == "/api/lookup":
                q = (qs.get("q") or [""])[0]
                try:
                    info = ctx.lookup_service.lookup(q)
                except ValueError as exc:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                info["existing"] = ctx.store.find_by_word(info["word"])
                self._send_ok(info)
                return

            if path == "/api/tts":
                text = " ".join((qs.get("text") or [""])[0].strip().split())
                accent = (qs.get("accent") or ["us"])[0]
                if not text:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "朗读内容不能为空")
                    return
                if len(text) > 200:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST, "单次朗读内容不能超过 200 个字符"
                    )
                    return
                try:
                    audio_bytes = ctx.tts_fetcher(
                        text, accent, ctx.tts_timeout_sec
                    )
                except ValueError as exc:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    self._send_error_json(
                        HTTPStatus.BAD_GATEWAY, f"语音合成服务暂不可用: {exc}"
                    )
                    return

                self._send_bytes(HTTPStatus.OK, "audio/mpeg", audio_bytes)
                return

            if path == "/api/words":
                q = (qs.get("q") or [""])[0]
                status = (qs.get("status") or ["all"])[0]
                tag = (qs.get("tag") or [""])[0]
                sort = (qs.get("sort") or ["recent"])[0]
                self._send_ok(
                    ctx.store.list_words(q=q, status=status, tag=tag, sort=sort)
                )
                return

            if path == "/api/export":
                fmt = (qs.get("format") or ["json"])[0].lower()
                if fmt not in ("json", "csv"):
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST, "format 仅支持 json 或 csv"
                    )
                    return
                ctype, text = ctx.store.export_words(fmt=fmt)
                filename = f"vocab-book.{fmt}"
                self._send_bytes(
                    HTTPStatus.OK,
                    ctype,
                    text.encode("utf-8"),
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="{filename}"'
                    },
                )
                return

            item_match = WORD_ITEM_RE.match(path)
            if item_match:
                word_id = int(item_match.group(1))
                record = ctx.store.get_word(word_id)
                if not record:
                    self._send_error_json(HTTPStatus.NOT_FOUND, "词条不存在")
                    return
                self._send_ok(record)
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/api/auth/logout":
                self._send_ok(
                    {"authenticated": False},
                    extra_headers={
                        "Set-Cookie": (
                            f"{SESSION_COOKIE_NAME}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"
                        )
                    },
                )
                return

            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
                return

            if path == "/api/auth/login":
                if not isinstance(body, dict):
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST, "请求体必须是 JSON 对象"
                    )
                    return
                if not ctx.access_token:
                    self._send_ok({"authenticated": True})
                    return
                token = str(body.get("token", "")).strip()
                if not token or not hmac.compare_digest(token, ctx.access_token):
                    self._send_error_json(HTTPStatus.UNAUTHORIZED, "访问口令错误")
                    return
                self._send_ok(
                    {"authenticated": True},
                    extra_headers={
                        "Set-Cookie": (
                            f"{SESSION_COOKIE_NAME}={ctx.session_token}; "
                            "HttpOnly; SameSite=Lax; Path=/; Max-Age=2592000"
                        )
                    },
                )
                return

            if not self._require_auth():
                return

            if path == "/api/words":
                if not isinstance(body, dict):
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST, "请求体必须是 JSON 对象"
                    )
                    return
                upsert = bool(body.get("upsert", False))
                try:
                    record, created = ctx.store.create_word(body, upsert=upsert)
                except DuplicateWordError as exc:
                    self._send_error_json(
                        HTTPStatus.CONFLICT,
                        str(exc),
                        extra={"existing": exc.existing},
                    )
                    return
                except ValueError as exc:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
                    return

                status = HTTPStatus.CREATED if created else HTTPStatus.OK
                self._send_ok({"word": record, "created": created}, status=status)
                return

            if path == "/api/import":
                if isinstance(body, list):
                    items = body
                    overwrite = False
                elif isinstance(body, dict) and isinstance(body.get("items"), list):
                    items = body["items"]
                    overwrite = bool(body.get("overwrite", False))
                else:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "导入数据需为 JSON 数组或包含 items 数组的对象",
                    )
                    return

                summary = ctx.store.import_words(items, overwrite=overwrite)
                self._send_ok(summary)
                return

            review_match = WORD_REVIEW_RE.match(path)
            if review_match:
                if not isinstance(body, dict) or "remembered" not in body:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST, "必须提供 remembered 布尔字段"
                    )
                    return
                word_id = int(review_match.group(1))
                remembered = bool(body["remembered"])
                mark_mastered = (
                    bool(body["mark_mastered"])
                    if "mark_mastered" in body and body["mark_mastered"] is not None
                    else None
                )
                updated = ctx.store.record_review(
                    word_id, remembered=remembered, mark_mastered=mark_mastered
                )
                if not updated:
                    self._send_error_json(HTTPStatus.NOT_FOUND, "词条不存在")
                    return
                self._send_ok(updated)
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")

        def do_PUT(self) -> None:
            if not self._require_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            item_match = WORD_ITEM_RE.match(parsed.path)
            if not item_match:
                self._send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")
                return

            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
                return

            if not isinstance(body, dict):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "请求体必须是 JSON 对象")
                return

            word_id = int(item_match.group(1))
            try:
                updated = ctx.store.update_word(word_id, body)
            except DuplicateWordError as exc:
                self._send_error_json(
                    HTTPStatus.CONFLICT,
                    str(exc),
                    extra={"existing": exc.existing},
                )
                return
            except ValueError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
                return

            if not updated:
                self._send_error_json(HTTPStatus.NOT_FOUND, "词条不存在")
                return
            self._send_ok(updated)

        def do_DELETE(self) -> None:
            if not self._require_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            item_match = WORD_ITEM_RE.match(parsed.path)
            if not item_match:
                self._send_error_json(HTTPStatus.NOT_FOUND, "接口不存在")
                return

            word_id = int(item_match.group(1))
            deleted = ctx.store.delete_word(word_id)
            if not deleted:
                self._send_error_json(HTTPStatus.NOT_FOUND, "词条不存在")
                return
            self._send_ok({"deleted": True, "id": word_id})

    return VocabRequestHandler


def create_server(
    host: str,
    port: int,
    ctx: VocabAppContext,
) -> ThreadingHTTPServer:
    """构建多线程 HTTPServer 实例（允许端口复用，方便开发重启）。"""

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    return ReusableThreadingHTTPServer((host, port), make_handler(ctx))
