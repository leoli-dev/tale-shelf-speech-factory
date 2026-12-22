"""为受信任的客户端实例提供四项需要鉴权的操作。"""

import argparse
from taleshelf_factory.config import network
import asyncio
import errno
import os
import json
import secrets
from contextlib import asynccontextmanager
from typing import Literal, Annotated
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Header, Response, Request
from starlette.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse
from pydantic import UUID4, BaseModel, Field
from taleshelf_factory.paths import ROOT
from taleshelf_factory.processing.section import (
    Configuration,
    Section,
    DEFAULT_FAILED_CHAR_PERCENT,
)
from taleshelf_factory.api.documentation import localize
from taleshelf_factory.api.uploads import Limits, form_parts, read_section
from taleshelf_factory.processing.workplan import UNIT_CHARS
from taleshelf_factory.storage.store import Storage, Problem
from taleshelf_factory.scheduler.queue import Scheduler
from taleshelf_factory.speedlab.pipeline import leased
from taleshelf_factory.speedlab.runtime import has_runtime
from taleshelf_factory.api.schemas import QualityReport, QualitySummary, Timeline


class Counts(BaseModel):
    percent: int
    approved: int
    total: int
    attempts: int


class FileInfo(BaseModel):
    bytes: int
    sha256: str


class Files(BaseModel):
    audio: FileInfo
    timeline: FileInfo
    quality: FileInfo


class Result(BaseModel):
    quality: QualitySummary | None = None
    duration_ms: int
    parts: Files


class Issue(BaseModel):
    start_char: int
    end_char: int
    reasons: list[str]


class Frame(BaseModel):
    file: str
    line: int
    function: str | None = None


class Diagnostic(BaseModel):
    cause: str
    exception: str | None = None
    frames: list[Frame] = Field(default_factory=list)
    exit_code: int | None = None


class Failure(BaseModel):
    quality: QualitySummary | None = None
    code: str
    issues: list[Issue]
    reuse_until_ms: int | None = None
    diagnostic: Diagnostic | None = None


class Task(BaseModel):
    task_id: UUID4
    status: Literal["queued", "running", "succeeded", "failed"]
    phase: Literal[
        "queued",
        "waiting_gpu",
        "recovering",
        "loading",
        "synthesis_qa",
        "repairing",
        "encoding",
        "ready",
        "failed",
    ]
    progress: Counts
    request_sha256: str
    error: Failure | None
    resource_id: UUID4 | None
    result: Result | None


class Error(BaseModel):
    code: str


def error(status, code):
    return JSONResponse({"code": code}, status_code=status, headers={"Cache-Control": "no-store"})


MAX_BODY = Limits().body


class Guard:
    def __init__(self, app, secret, max_body=MAX_BODY):
        self.max_body = max_body
        self.app = app
        self.auth = ("Bearer " + secret).encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            hdr = scope["headers"]
            auth = [v for k, v in hdr if k == b"authorization"]
            if len(auth) != 1 or not secrets.compare_digest(auth[0], self.auth):
                return await error(401, "unauthorized")(scope, receive, send)
            if scope["method"] == "POST":
                size = [v for k, v in hdr if k == b"content-length"]
                if (
                    len(size) != 1
                    or not size[0].isdigit()
                    or any(k == b"transfer-encoding" for k, v in hdr)
                ):
                    return await error(411, "content_length_required")(scope, receive, send)
                if len(size[0]) > 16 or int(size[0]) > self.max_body:
                    return await error(413, "body_too_large")(scope, receive, send)

        async def versioned(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append((b"x-taleshelf-speech-factory", b"0.6"))
            await send(message)

        await self.app(scope, receive, versioned)


class Download(FileResponse):
    def __init__(self, store, tid, path, etag, part):
        super().__init__(
            path,
            media_type="audio/mpeg" if part == "audio" else "application/json",
            filename=path.name,
            headers={"ETag": f'"{etag}"', "Cache-Control": "private, no-store"},
        )
        self.store, self.tid = store, tid

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.store.release(self.tid)


def make_app(
    root,
    token,
    engine=None,
    *,
    repairs=2,
    limits=None,
    unit_chars=UNIT_CHARS,
    max_failed_char_percent=DEFAULT_FAILED_CHAR_PERCENT,
):
    limits = limits or Limits.configured()
    admission = asyncio.Semaphore(2)
    if not token.isascii() or not token.isprintable() or len(token) < 32 or token.strip() != token:
        raise RuntimeError("Set FACTORY_TOKEN to an independent random secret (min 32 ASCII characters)")

    @asynccontextmanager
    async def lifespan(app):
        with leased(Path(root), record_pid=True):
            app.state.store = Storage(
                root, unit_chars=unit_chars, max_failed_char_percent=max_failed_char_percent
            )
            worker = Scheduler(app.state.store, engine, repairs=repairs)
            worker.start()
            try:
                yield
            finally:
                worker.close()

    app = FastAPI(
        title="TaleShelfSpeechFactory",
        version="0.6.0",
        license_info={"name": "MITNC-1.0", "identifier": "LicenseRef-MITNC-1.0"},
        description="上传一节普通话书稿和已获授权的参考录音。成功后可下载整节 MP3、时间轴和质检报告。未通过片段的字数占比不超过设定上限时，仍可交付带警告的成品。",
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
    )
    app.add_middleware(Guard, secret=token, max_body=limits.body)

    @app.exception_handler(Problem)
    async def app_error(request, exc):
        return error(exc.status, exc.code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(422, "invalid_request")

    faults = {i: {"model": Error} for i in [401, 404, 410, 422]}

    @app.post(
        "/v1/tasks",
        response_model=Task,
        status_code=202,
        summary="提交整节合成任务",
        operation_id="createTask",
        responses={
            **faults,
            200: {"model": Task, "description": "任务 ID 和输入均相同，返回已有任务。"},
            **{i: {"model": Error} for i in [400, 409, 411, 413, 429, 507]},
            503: {"model": Error, "description": "尚未安装选定的模型"},
        },
    )
    async def submit(
        request: Request,
        response: Response,
        idempotency_key: Annotated[
            UUID4,
            Header(alias="Idempotency-Key", description="同一次整节任务始终使用相同的 UUIDv4。"),
        ],
    ):
        def accept(form):
            spec, wav = read_section(form, limits)
            return app.state.store.submit(
                str(idempotency_key), spec, wav, available=has_runtime if engine is None else None
            )

        try:
            async with admission, form_parts(request, limits) as form:
                result, new = await run_in_threadpool(accept, form)
        except (ValueError, UnicodeError, OverflowError):
            return error(422, "invalid_section_or_reference")
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                return error(507, "storage_low")
            raise
        response.status_code = 202 if new else 200
        response.headers["Cache-Control"] = "no-store"
        response.headers["Location"] = "/v1/tasks/" + result["task_id"]
        return result

    @app.get(
        "/v1/tasks/{task_id}",
        response_model=Task,
        responses=faults,
        summary="查询任务进度与结果",
        operation_id="getTask",
    )
    def get(task_id: UUID4, response: Response):
        t = app.state.store.get(str(task_id))
        response.headers["Cache-Control"] = "no-store"
        if t["status"] in ("running", "queued"):
            response.headers["Retry-After"] = "3"
        return t

    @app.delete(
        "/v1/tasks/{task_id}",
        status_code=204,
        responses={401: faults[401], 422: faults[422]},
        summary="撤销任务并删除资源",
        operation_id="deleteTask",
    )
    def delete(task_id: UUID4):
        """撤销任务和全部文件。已发出的 GPU 工作可以完成，但不会再发布成品。"""
        app.state.store.delete(str(task_id))
        return Response(status_code=204)

    binary = {
        "audio/mpeg": {"schema": {"type": "string", "format": "binary"}},
        "application/json": {"schema": {"type": "object"}},
    }

    @app.get(
        "/v1/resources/{resource_id}",
        response_class=Response,
        summary="下载整节音频、时间轴或质检报告",
        operation_id="getResource",
        responses={
            **faults,
            200: {"content": binary},
            206: {"content": binary},
            416: {"description": "请求的字节范围无效"},
            503: {"model": Error},
        },
    )
    def download(resource_id: UUID4, part: Literal["audio", "timeline", "quality"] = "audio"):
        st = app.state.store
        tid, path, meta = st.acquire(str(resource_id), part)
        return Download(st, tid, path, meta["sha256"], part)

    return app


def contract():
    doc = make_app(ROOT / "data", secrets.token_hex(32)).openapi()
    doc["components"]["securitySchemes"] = {"factoryKey": {"type": "http", "scheme": "bearer"}}
    doc["security"] = [{"factoryKey": []}]
    schemas = doc["components"]["schemas"]
    for kind in (Configuration, Section, Timeline, QualityReport):
        section = kind.model_json_schema(ref_template="#/components/schemas/{model}")
        schemas.update(section.pop("$defs", {}))
        schemas[kind.__name__] = section
    content = doc["paths"]["/v1/resources/{resource_id}"]["get"]["responses"]["200"]["content"]
    content["application/json"]["schema"] = {
        "oneOf": [
            {"$ref": "#/components/schemas/Timeline"},
            {"$ref": "#/components/schemas/QualityReport"},
        ]
    }

    def file_field(description):
        return {"type": "string", "format": "binary", "description": description}

    reference = file_field("已获授权的单声道 PCM16 WAV，时长 3–30 秒，默认上限 16 MiB。")
    schemas["SectionFiles"] = {
        "type": "object",
        "required": ["config", "text", "reference"],
        "additionalProperties": False,
        "properties": {
            "config": dict(
                file_field("符合 Configuration 的 UTF-8 JSON 文件，不含 text 字段，默认上限 16 MiB。"),
                contentMediaType="application/json",
                contentSchema={"$ref": "#/components/schemas/Configuration"},
            ),
            "text": file_field(
                "UTF-8 TXT 文件，开头可含 BOM。保留原始 CRLF 与字符偏移，默认上限 16 MiB。"
            ),
            "reference": reference,
        },
    }
    schemas["LegacySectionForm"] = {
        "type": "object",
        "required": ["spec", "reference"],
        "additionalProperties": False,
        "properties": {
            "spec": {
                "type": "string",
                "description": "旧版含正文的 UTF-8 JSON 字符串，不要指定文件名。",
                "contentMediaType": "application/json",
                "contentSchema": {"$ref": "#/components/schemas/Section"},
            },
            "reference": reference,
        },
    }
    doc["paths"]["/v1/tasks"]["post"]["requestBody"] = {
        "required": True,
        "description": "只能选择一种 multipart 格式。必须提供 Content-Length，请求总大小默认上限为 64 MiB。",
        "content": {
            "multipart/form-data": {
                "schema": {
                    "oneOf": [
                        {"$ref": "#/components/schemas/SectionFiles"},
                        {"$ref": "#/components/schemas/LegacySectionForm"},
                    ]
                },
                "encoding": {
                    "config": {"contentType": "application/json"},
                    "text": {"contentType": "text/plain; charset=utf-8"},
                    "reference": {"contentType": "audio/wav"},
                },
            }
        },
    }
    localize(doc)
    return doc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=network()["api_port"])
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--schema", action="store_true")
    if os.name == "posix":
        ap.add_argument("--local-key", action="store_true", help="使用数据目录内的私有密钥")
    ap.add_argument("--unit-chars", type=int, default=UNIT_CHARS)
    ap.add_argument(
        "--max-failed-char-percent",
        type=float,
        default=os.environ.get("FACTORY_MAX_FAILED_CHAR_PERCENT", DEFAULT_FAILED_CHAR_PERCENT),
    )
    for part in ("body", "config", "text", "reference"):
        ap.add_argument(f"--max-{part}-mib", type=int)
    args = ap.parse_args()
    if args.schema:
        print(json.dumps(contract(), ensure_ascii=False, indent=2))
        return
    if not 1 <= args.port <= 65535:
        ap.error("--port must be between 1 and 65535")
    if not 0 <= args.max_failed_char_percent <= 100:
        ap.error("--max-failed-char-percent must be between 0 and 100")
    if not 256 <= args.unit_chars <= 50000:
        ap.error("--unit-chars must be between 256 and 50000")
    for part in ("body", "config", "text", "reference"):
        value = getattr(args, f"max_{part}_mib")
        if value is not None:
            if not 1 <= value <= 999999:
                ap.error(f"--max-{part}-mib must be between 1 and 999999")
            os.environ[f"FACTORY_MAX_{part.upper()}_MIB"] = str(value)
    token = os.environ.pop("FACTORY_TOKEN", "")
    if os.name == "posix" and args.local_key and not token:
        from taleshelf_factory.linux import service_key

        token = service_key(args.data, create=True)
    server = make_app(
        args.data.resolve(),
        token,
        unit_chars=args.unit_chars,
        max_failed_char_percent=args.max_failed_char_percent,
    )
    uvicorn.run(
        server, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False, workers=1
    )


if __name__ == "__main__":
    main()
