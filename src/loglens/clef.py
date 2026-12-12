"""Parse CLEF JSON events from individual lines or a file stream."""

import gzip
import json
import logging
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from loglens.models import LogEvent

DEFAULT_MAX_LINE_BYTES = 1024 * 1024

logger = logging.getLogger(__name__)


@contextmanager
def open_log_file(path: str | Path) -> Iterator[TextIO]:
    """Open a plain UTF-8 log or stream a .clef.gz log as UTF-8."""
    open_stream = gzip.open if Path(path).name.lower().endswith(".clef.gz") else open
    try:
        with open_stream(path, "rt", encoding="utf-8") as stream:
            yield stream
    except (gzip.BadGzipFile, EOFError, zlib.error) as error:
        raise gzip.BadGzipFile(f"{path}: {error}") from error


def iter_log_lines(
    stream: TextIO, *, max_line_bytes: int = DEFAULT_MAX_LINE_BYTES
) -> Iterator[str | None]:
    """Yield lines, using None for records over the UTF-8 byte limit.

    The limit excludes line endings. The text stream normalizes them to LF.
    """
    if max_line_bytes < 1:
        raise ValueError("max_line_bytes must be positive")

    # Each character takes at least one byte. Read one extra character
    # to distinguish a line at the limit from an oversized one.
    read_size = max_line_bytes + 1
    while line := stream.readline(read_size):
        if len(line.removesuffix("\n").encode("utf-8")) <= max_line_bytes:
            yield line
            continue

        yield None
        while len(line) == read_size and not line.endswith("\n"):
            line = stream.readline(read_size)


def read_files(
    paths: Iterable[str | Path],
    *,
    strict: bool = True,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
) -> Iterator[LogEvent]:
    """Yield events from each path in input order, preserving source locations.

    Paths are consumed lazily and only one file is opened at a time. Parsing
    and file errors follow read_file's rules. Close the iterator when stopping
    early to release the current file.
    """
    for path in paths:
        yield from read_file(path, strict=strict, max_line_bytes=max_line_bytes)


def read_file(
    path: str | Path,
    *,
    strict: bool = True,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
) -> Iterator[LogEvent]:
    """Yield events lazily with their source path and one-based line number.

    The UTF-8 file is opened on the first iteration and closed on exhaustion,
    an error, or explicit iterator.close(). Invalid lines and lines over
    max_line_bytes (excluding line endings) raise ValueError in strict mode.
    With strict=False they are skipped with a warning containing the source
    path, line number and reason. File errors propagate
    in either mode. Call close() when stopping iteration early to release the file.
    """
    with open_log_file(path) as stream:
        for line_number, line in enumerate(
            iter_log_lines(stream, max_line_bytes=max_line_bytes), start=1
        ):
            try:
                if line is None:
                    raise ValueError(f"CLEF line exceeds {max_line_bytes} bytes")
                event = parse_line(line)
            except ValueError as error:
                if strict:
                    raise
                logger.warning("%s:%d: %s", path, line_number, error)
                continue
            event.source = str(path)
            event.line_number = line_number
            yield event


_SERILOG_LEVELS = {
    level.lower(): level
    for level in ("Verbose", "Debug", "Information", "Warning", "Error", "Fatal")
}


def _normalize_level(value: object) -> str:
    """Return the canonical Serilog name or reject an unsupported level."""
    if isinstance(value, str):
        level = _SERILOG_LEVELS.get(value.lower())
        if level is not None:
            return level
    raise ValueError("CLEF level must be a standard Serilog level")


def parse_line(line: str) -> LogEvent:
    """Read a JSON object into an event, raising on malformed input.

    Timestamps are converted to UTC; timestamps without an offset assume UTC.
    Levels are matched case-insensitively to canonical Serilog names.
    Invalid timestamps and unsupported levels raise ValueError.
    Missing fields use the event model's defaults.
    Exceptions and nested context values are preserved without conversion.
    CLEF metadata is excluded from context; escaped @@ names lose one @.
    """
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("CLEF event must be a JSON object")

    timestamp = data.get("@t")
    if timestamp is not None:
        if not isinstance(timestamp, str):
            raise ValueError("CLEF timestamp must be an ISO 8601 string")
        timestamp = datetime.fromisoformat(timestamp)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        timestamp = timestamp.astimezone(UTC)

    return LogEvent(
        timestamp=timestamp,
        level=_normalize_level(data.get("@l", "Information")),
        message_template=data.get("@mt", ""),
        message=data.get("@m"),
        exception=data.get("@x"),
        properties={
            (key[1:] if key.startswith("@@") else key): value
            for key, value in data.items()
            if not key.startswith("@") or key.startswith("@@")
        },
    )


def format_line(event: LogEvent) -> str:
    """Encode one CLEF event, keeping its original location outside the context."""
    data = {
        ("@" + key if key.startswith("@") else key): value
        for key, value in event.properties.items()
    }
    data["@l"] = event.level
    data["@mt"] = event.message_template
    if event.timestamp is not None:
        data["@t"] = event.timestamp.isoformat()
    if event.message is not None:
        data["@m"] = event.message
    if event.exception is not None:
        data["@x"] = event.exception
    if event.source is not None or event.line_number is not None:
        data["@loglens"] = {"source": event.source, "line_number": event.line_number}
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
