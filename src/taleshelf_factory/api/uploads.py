"""限制分部上传的大小，各项字节上限按编码后的上传内容计算。"""

import os
from contextlib import asynccontextmanager
from dataclasses import dataclass

from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from taleshelf_factory.processing.section import Configuration, Section, canonical
from taleshelf_factory.storage.store import Problem

MIB = 1024**2


@dataclass(frozen=True)
class Limits:
    body: int = 64 * MIB
    config: int = 16 * MIB
    text: int = 16 * MIB
    reference: int = 16 * MIB

    def __post_init__(self):
        for key in ("body", "config", "text", "reference"):
            value = getattr(self, key)
            if type(value) is not int or value <= 0:
                raise ValueError(f"Invalid {key} upload limit")

    @classmethod
    def configured(cls):
        defaults = cls()
        values = {}
        for field in ("body", "config", "text", "reference"):
            name = f"FACTORY_MAX_{field.upper()}_MIB"
            value = os.environ.get(name)
            if value is not None:
                if not value.isascii() or not value.isdigit() or len(value) > 6 or int(value) == 0:
                    raise ValueError(f"{name} must be a positive integer in MiB")
                values[field] = int(value) * MIB
            else:
                values[field] = getattr(defaults, field)
        return cls(**values)

    def parts(self):
        return dict(
            config=self.config, text=self.text, reference=self.reference, spec=self.config + self.text
        )


class TaskParser(MultiPartParser):
    """Stop oversized parts as they arrive, before the framework rolls more data to disk."""

    def __init__(self, headers, stream, limits):
        super().__init__(
            headers, stream, max_files=3, max_fields=1, max_part_size=limits.config + limits.text
        )
        self.cap = limits.parts()
        self.names = set()
        self.finished = False

    def on_part_begin(self):
        super().on_part_begin()
        self.size = 0
        self.header_bytes = 0

    def _header(self, size):
        self.header_bytes += size
        if self.header_bytes > 16 * 1024:
            raise Problem(413, "part_headers_too_large")

    def on_header_field(self, data, start, end):
        self._header(end - start)
        super().on_header_field(data, start, end)

    def on_header_value(self, data, start, end):
        self._header(end - start)
        super().on_header_value(data, start, end)

    def on_headers_finished(self):
        super().on_headers_finished()
        part = self._current_part
        name = part.field_name
        if name not in self.cap or name in self.names or (part.file is None) != (name == "spec"):
            raise Problem(422, "invalid_parts")
        self.names.add(name)
        if "spec" in self.names and self.names & {"config", "text"}:
            raise Problem(422, "invalid_parts")

    def on_part_data(self, data, start, end):
        name = self._current_part.field_name
        self.size += end - start
        if self.size > self.cap[name]:
            raise Problem(413, name + "_too_large")
        super().on_part_data(data, start, end)

    def on_part_end(self):
        # Starlette normally falls back to Latin-1 on decoding errors. Preserve strict UTF-8.
        if self._current_part.field_name == "spec":
            try:
                value = self._current_part.data.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise Problem(422, "invalid_utf8") from exc
            self.items.append(("spec", value))
        else:
            super().on_part_end()

    def on_end(self):
        self.finished = True


@asynccontextmanager
async def form_parts(request, limits):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise Problem(422, "invalid_parts")
    expected = int(request.headers["content-length"])

    async def stream():
        seen = 0
        async for chunk in request.stream():
            seen += len(chunk)
            if seen > limits.body:
                raise Problem(413, "body_too_large")
            if seen > expected:
                raise Problem(400, "length_mismatch")
            yield chunk
        if seen != expected:
            raise Problem(400, "length_mismatch")

    parser = TaskParser(request.headers, stream(), limits)
    try:
        form = await parser.parse()
    except (MultiPartException, ClientDisconnect, ValueError, LookupError) as exc:
        raise Problem(422, "invalid_parts") from exc
    try:
        if not parser.finished or set(form) not in (
            {"config", "text", "reference"},
            {"spec", "reference"},
        ):
            raise Problem(422, "invalid_parts")
        yield form
    finally:
        await form.close()
        if not parser.finished:
            # A truncated final part has no entry in FormData and is still open.
            for handle in parser._files_to_close_on_error:
                if not handle.closed:
                    handle.close()


def read_section(form, limits):
    try:
        if "spec" in form:
            section = Section.model_validate_json(form["spec"])
            if len(section.text.encode("utf8")) > limits.text:
                raise Problem(413, "text_too_large")
            if (
                len(canonical(section.model_dump(exclude={"text"}, exclude_unset=True)).encode("utf8"))
                > limits.config
            ):
                raise Problem(413, "config_too_large")
        else:
            config = Configuration.model_validate_json(form["config"].file.read().decode("utf-8-sig"))
            text = form["text"].file.read().decode("utf-8-sig")
            section = Section(**{k: getattr(config, k) for k in config.model_fields_set}, text=text)
    except UnicodeDecodeError as exc:
        raise Problem(422, "invalid_utf8") from exc
    return section, form["reference"].file.read()
