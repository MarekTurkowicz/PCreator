"""Store normalized log events in DuckDB."""

import json
import math
import re
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import file_digest
from importlib.resources import files
from itertools import groupby
from pathlib import Path
from statistics import mean
from typing import TYPE_CHECKING

import duckdb

from loglens.clef import read_file
from loglens.models import LogEvent

if TYPE_CHECKING:
    import pandas as pd

_LEVEL_RANKS = {
    level.lower(): rank
    for rank, level in enumerate(
        ("Verbose", "Debug", "Information", "Warning", "Error", "Fatal"), start=1
    )
}


def query_dataframe(
    connection: duckdb.DuckDBPyConnection,
    query: str,
    parameters: Sequence[object] | None = None,
) -> "pd.DataFrame":
    """Execute SQL and return its result as a pandas DataFrame.

    Bind values through parameters using SQL placeholders (?), rather than
    interpolating them into query. Column names and pandas dtypes come from
    DuckDB, including for empty results; SQL NULL values become pandas missing
    values. Timestamp timezones follow the connection's timezone setting.
    The complete result is loaded into memory. The caller owns the connection.
    """
    return connection.execute(query, parameters).fetchdf()


def open_database(path: str | Path) -> duckdb.DuckDBPyConnection:
    """Open or create a persistent database and initialize its event schema.

    The caller owns the returned connection and must close it, for example by
    using it as a context manager. Existing events are preserved on reopening.
    The parent directory must already exist.
    """
    connection = duckdb.connect(str(path))
    try:
        create_schema(connection)
    except Exception:
        connection.close()
        raise
    return connection


def create_schema(connection: duckdb.DuckDBPyConnection) -> None:
    """Create the events table on a caller-owned connection if it is absent.

    Timestamps retain their timezone semantics, arbitrary properties use JSON,
    and optional event fields may be NULL. Existing tables and rows are preserved.
    """
    schema = files("loglens").joinpath("sql/schema.sql").read_text(encoding="utf-8")
    connection.execute(schema)


def count_events_by_level(
    connection: duckdb.DuckDBPyConnection,
) -> list[tuple[str, int]]:
    """Count all events by level, ordered alphabetically by level name.

    Only levels present in the database are returned; an empty table yields
    an empty list. The caller retains ownership of the connection.
    """
    query = files("loglens").joinpath("sql/count_events_by_level.sql").read_text(
        encoding="utf-8"
    )
    return connection.execute(query).fetchall()


def _request_query(filename: str) -> str:
    """Share path validation and optional method labels across request metrics."""
    sql = files("loglens").joinpath("sql")
    return (
        sql.joinpath("request_endpoints.sql").read_text(encoding="utf-8")
        + sql.joinpath(filename).read_text(encoding="utf-8")
    )


def count_requests_by_endpoint(
    connection: duckdb.DuckDBPyConnection,
    *,
    by_method: bool = False,
) -> list[tuple[str, int, float]]:
    """Return (endpoint, request count, error fraction) sorted by endpoint.

    Each event with a nonblank string RequestPath counts as one request,
    regardless of its duration or timestamp. Paths are preserved verbatim.
    Error and Fatal events count as errors; the fraction is between 0 and 1.
    Missing or invalid paths are ignored and empty input yields no rows.
    The caller retains ownership of the connection.
    With by_method, prefix paths with the method or ? for missing or invalid methods.
    """
    query = _request_query("count_requests_by_endpoint.sql")
    return connection.execute(query, [by_method]).fetchall()


def count_status_codes_by_endpoint(
    connection: duckdb.DuckDBPyConnection,
) -> list[tuple[str, int, int]]:
    """Return (endpoint, HTTP status code, request count) sorted by path and code.

    Count only nonblank string RequestPath values with an integer StatusCode
    from 100 through 599. Paths retain their original spelling.
    """
    query = files("loglens").joinpath(
        "sql/count_status_codes_by_endpoint.sql"
    ).read_text(encoding="utf-8")
    return connection.execute(query).fetchall()


def _time_bounds(
    start: datetime | None, end: datetime | None
) -> tuple[datetime | None, datetime | None]:
    if start is not None and start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end is not None and end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    if start is not None and end is not None and start > end:
        raise ValueError("start must be before or equal to end")
    return start, end


@contextmanager
def stats_database(
    database: Path, *, start: datetime | None = None, end: datetime | None = None
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Scope all stats queries to an inclusive interval."""
    start, end = _time_bounds(start, end)
    with duckdb.connect(str(database), read_only=True) as connection:
        if start is not None or end is not None:
            # The temporary table shadows the persisted events only for this connection.
            query = files("loglens").joinpath("sql/stats_period.sql").read_text(
                encoding="utf-8"
            )
            connection.execute(query, [start, start, end, end])
        yield connection


def slowest_requests(
    connection: duckdb.DuckDBPyConnection,
    *,
    limit: int = 10,
    path: str | None = None,
    method: str | None = None,
    status: int | None = None,
    min_ms: float = 0,
    start: datetime | None = None,
    end: datetime | None = None,
    show_source: bool = False,
    show_correlation_id: bool = False,
) -> list[
    tuple[datetime | None, str, float]
    | tuple[datetime | None, str, float, str | None]
    | tuple[datetime | None, str, float, str | None, int | None]
    | tuple[datetime | None, str, float, str | None, str | None, int | None]
]:
    """Rank timed requests by duration in ms, breaking ties by time then endpoint."""
    if status is not None and (not isinstance(status, int) or not 100 <= status <= 599):
        raise ValueError("Expected an integer HTTP status code from 100 to 599.")
    if not math.isfinite(min_ms) or min_ms < 0:
        raise ValueError("Expected a finite, non-negative duration.")
    start, end = _time_bounds(start, end)
    query = _request_query("slowest_requests.sql")
    params = [True, path, method, status, status, start, start, end, end]
    params.extend([show_correlation_id, min_ms, limit])
    rows = connection.execute(query, params).fetchall()
    if show_correlation_id:
        return rows if show_source else [row[:4] for row in rows]
    if show_source:
        return [row[:3] + row[4:] for row in rows]
    return [row[:3] for row in rows]


def response_time_percentiles_by_endpoint(
    connection: duckdb.DuckDBPyConnection,
    *,
    by_method: bool = False,
) -> list[tuple[str, float, float, float]]:
    """Return (endpoint, p50, p95, p99) durations in milliseconds, sorted by path.

    Percentiles use linear interpolation between ordered observations. Only
    nonblank string RequestPath values and finite, nonnegative numeric Elapsed
    values contribute; booleans and numeric strings are ignored. Paths retain
    their original spelling. Endpoints without valid durations are omitted,
    and empty input yields no rows. The caller owns the connection.
    With by_method, prefix paths with the method or ? for missing or invalid methods.
    """
    query = _request_query("response_time_percentiles_by_endpoint.sql")
    return connection.execute(query, [by_method]).fetchall()


def count_errors_by_time(
    connection: duckdb.DuckDBPyConnection,
    *,
    bucket_size: timedelta = timedelta(minutes=1),
    fill_gaps: bool = False,
) -> list[tuple[datetime, int]]:
    """Count dated Error and Fatal events in fixed, positive time buckets.

    Buckets are anchored at the Unix epoch in UTC and include their start,
    excluding their end. Return UTC bucket starts in chronological order.
    With fill_gaps, include zero counts between the first and last error
    buckets. A range without dated errors returns an empty list. The caller
    owns the connection. The default bucket duration is one minute.
    """
    if bucket_size <= timedelta(0):
        raise ValueError("bucket_size must be positive")
    query = files("loglens").joinpath("sql/count_errors_by_time.sql").read_text(
        encoding="utf-8"
    )
    rows = connection.execute(query, [bucket_size]).fetchall()
    counts = [(stamp.astimezone(timezone.utc), count) for stamp, count in rows]
    if not fill_gaps or not counts:
        return counts

    first, last = counts[0][0], counts[-1][0]
    counts_by_start = dict(counts)
    filled = []
    for index in range((last - first) // bucket_size + 1):
        stamp = first + index * bucket_size
        filled.append((stamp, counts_by_start.get(stamp, 0)))
    return filled


def rolling_error_baseline(
    connection: duckdb.DuckDBPyConnection,
    *,
    window_size: int,
    bucket_size: timedelta = timedelta(minutes=1),
) -> list[tuple[datetime, int, float | None]]:
    """Return (UTC bucket start, error count, mean of preceding counts).

    The window contains up to window_size previous buckets, including zero
    counts for gaps. Use the available history while the window fills and
    return None for the first bucket. The caller owns the connection.
    """
    if window_size <= 0:
        raise ValueError("window_size must be positive")
    counts = count_errors_by_time(connection, bucket_size=bucket_size, fill_gaps=True)
    result = []
    window_total = 0
    for index, (stamp, count) in enumerate(counts):
        history_size = min(index, window_size)
        baseline = window_total / history_size if history_size else None
        result.append((stamp, count, baseline))
        window_total += count
        if index >= window_size:
            window_total -= counts[index - window_size][1]
    return result


def detect_error_spikes(
    connection: duckdb.DuckDBPyConnection,
    *,
    window_size: int,
    bucket_size: timedelta = timedelta(minutes=1),
    multiplier: float = 2.0,
) -> list[tuple[datetime, int, float]]:
    """Return (UTC bucket start, error count, baseline) for each spike.

    A positive count at or above multiplier times the baseline is a spike.
    A zero baseline makes any positive count a spike. Skip the first bucket
    because it has no preceding history.
    """
    if not math.isfinite(multiplier) or multiplier <= 1:
        raise ValueError("multiplier must be finite and greater than 1")

    return [
        (stamp, count, baseline)
        for stamp, count, baseline in rolling_error_baseline(
            connection, window_size=window_size, bucket_size=bucket_size
        )
        if baseline is not None and count > 0 and count >= baseline * multiplier
    ]


def detect_response_time_spikes(
    connection: duckdb.DuckDBPyConnection,
    *,
    window_size: int,
    bucket_size: timedelta = timedelta(minutes=1),
    min_observations: int = 5,
    multiplier: float = 2.0,
) -> list[tuple[datetime, str, float, float]]:
    """Return (UTC bucket start, endpoint, p95 in ms, baseline in ms).

    Only buckets with at least min_observations valid durations qualify.
    The baseline is the mean of qualified p95 values from the previous
    window_size time buckets for the same endpoint. Flag a positive p95
    at or above multiplier times that baseline. Skip buckets without history.
    Results are ordered by bucket start and endpoint.
    """
    if window_size <= 0:
        raise ValueError("window_size must be positive")
    if bucket_size <= timedelta(0):
        raise ValueError("bucket_size must be positive")
    if min_observations <= 0:
        raise ValueError("min_observations must be positive")
    if not math.isfinite(multiplier) or multiplier <= 1:
        raise ValueError("multiplier must be finite and greater than 1")

    query = files("loglens").joinpath("sql/response_time_p95_by_bucket.sql").read_text(
        encoding="utf-8"
    )
    buckets = connection.execute(query, [bucket_size, min_observations]).fetchall()
    spikes = []
    for endpoint, endpoint_buckets in groupby(buckets, key=lambda row: row[0]):
        history: deque[tuple[datetime, float]] = deque()
        for _, stamp, p95 in endpoint_buckets:
            stamp = stamp.astimezone(timezone.utc)
            while history and (stamp - history[0][0]) // bucket_size > window_size:
                history.popleft()
            if history:
                baseline = mean(value for _, value in history)
                if p95 > 0 and p95 >= baseline * multiplier:
                    spikes.append((stamp, endpoint, p95, baseline))
            history.append((stamp, p95))
    return sorted(spikes)


def filter_events(
    connection: duckdb.DuckDBPyConnection,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    since: str | None = None,
    clock: Callable[[], datetime] | None = None,
    min_level: str | None = None,
    context_key: str | None = None,
    context_value: object = None,
    message_contains: str | None = None,
    ignore_case: bool = False,
    has_exception: bool = False,
    source: str | None = None,
    limit: int | None = None,
    count_only: bool = False,
) -> list[LogEvent] | int:
    """Return events in an inclusive time range, ordered by timestamp.

    Either bound may be omitted. Naive bounds mean UTC, like CLEF timestamps.
    Instead of start, since accepts a positive integer followed by s, m, h, d
    or w. Its lower bound is clock() minus that duration; the default clock is
    the current UTC time. Naive clock values also mean UTC. End is independent
    of the clock, and defaults to no upper bound.
    Undated events are returned last only when neither bound is supplied.
    min_level includes that severity and higher in Serilog order: Verbose,
    Debug, Information, Warning, Error, Fatal. Names are case-insensitive;
    unsupported names raise ValueError. None leaves severity unrestricted.
    context_key selects a literal, case-sensitive top-level property name.
    Its JSON value must equal context_value, including its type. A missing
    property never matches, even when the expected value is None (JSON null).
    None as context_key disables this filter; context_value is then ignored.
    message_contains matches a literal fragment of the exception or rendered
    message, falling back to the template when the message is absent.
    Set has_exception to require non-empty exception text.
    Set ignore_case to compare lowercase text and fragment.
    Set source to match the exact path recorded during ingestion.
    Set count_only to count all matching events before applying the limit.
    A positive limit caps the number of matches; None leaves it unrestricted.
    The caller retains ownership of the connection.
    """
    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive")
    minimum_rank = None
    if min_level is not None:
        if not isinstance(min_level, str) or min_level.lower() not in _LEVEL_RANKS:
            raise ValueError("min_level must be a standard Serilog level")
        minimum_rank = _LEVEL_RANKS[min_level.lower()]
    if since is not None:
        if start is not None:
            raise ValueError("since and start cannot be used together")
        match = re.fullmatch(r"([0-9]+)([smhdw])", since)
        if match is None:
            raise ValueError(
                "since must be a positive integer with unit s, m, h, d or w"
            )
        try:
            amount = int(match[1])
            if amount <= 0:
                raise ValueError("since must be positive")
            seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
            duration = timedelta(seconds=amount * seconds[match[2]])
        except (ValueError, OverflowError) as error:
            raise ValueError("since duration is invalid or out of range") from error
        now = clock() if clock is not None else datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        try:
            start = now.astimezone(timezone.utc) - duration
        except OverflowError as error:
            raise ValueError("since duration is out of range") from error
    start, end = _time_bounds(start, end)

    query = files("loglens").joinpath("sql/filter_events.sql").read_text(
        encoding="utf-8"
    )
    context_path = None
    expected_json = None
    if context_key is not None:
        # JSON Pointer keeps punctuation literal, including dots and quotes.
        context_path = "/" + context_key.replace("~", "~0").replace("/", "~1")
        expected_json = json.dumps(
            context_value, allow_nan=False, separators=(",", ":")
        )
    params = [
        start, start, end, end,
        minimum_rank, minimum_rank,
        context_path, context_path, expected_json,
        message_contains, ignore_case,
        message_contains, message_contains, message_contains, message_contains,
        has_exception, source, source,
    ]
    if count_only:
        count_query = files("loglens").joinpath("sql/count_filtered_events.sql")
        query += count_query.read_text(encoding="utf-8")
        return connection.execute(query, params).fetchone()[0]

    list_query = files("loglens").joinpath("sql/list_filtered_events.sql")
    query += list_query.read_text(encoding="utf-8")
    rows = connection.execute(query, [*params, limit]).fetchall()
    return [
        LogEvent(
            timestamp=row[0].astimezone(timezone.utc) if row[0] is not None else None,
            level=row[1],
            message_template=row[2],
            message=row[3],
            exception=row[4],
            properties=json.loads(row[5]),
            source=row[6],
            line_number=row[7],
        )
        for row in rows
    ]


def find_events_by_correlation_id(
    connection: duckdb.DuckDBPyConnection,
    correlation_id: str,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    min_level: str | None = None,
) -> list[LogEvent]:
    """Find events with an exact string match on the CLEF CorrelationId property.

    Return events in chronological order within inclusive time and severity bounds.
    Include undated events last only when both bounds are omitted.
    """
    if not isinstance(correlation_id, str):
        raise TypeError("correlation_id must be a string")
    return filter_events(
        connection,
        start=start,
        end=end,
        min_level=min_level,
        context_key="CorrelationId",
        context_value=correlation_id,
    )


def insert_events(
    connection: duckdb.DuckDBPyConnection,
    events: Iterable[LogEvent],
    *,
    batch_size: int = 1000,
) -> int:
    """Append events to an existing schema and return the inserted count.

    Consume the iterable lazily, buffering at most batch_size rows. The caller
    owns the connection and transaction; completed batches may remain if a later
    batch fails outside a transaction.
    """
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")

    query = files("loglens").joinpath("sql/insert_events.sql").read_text(
        encoding="utf-8"
    )
    batch = []
    inserted = 0
    for event in events:
        batch.append(
            (
                event.timestamp,
                event.level,
                event.message_template,
                event.message,
                event.exception,
                json.dumps(event.properties),
                event.source,
                event.line_number,
            )
        )
        if len(batch) == batch_size:
            connection.executemany(query, batch)
            inserted += len(batch)
            batch.clear()

    if batch:
        connection.executemany(query, batch)
        inserted += len(batch)
    return inserted


def _file_signature(path: Path) -> tuple[int, int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def ingest_files(
    connection: duckdb.DuckDBPyConnection, paths: Iterable[Path]
) -> int:
    """Import each new SHA-256 digest and its events in one transaction.

    The caller must supply a connection with no active transaction.
    """
    sql = files("loglens").joinpath("sql")
    connection.execute(sql.joinpath("ingest_schema.sql").read_text(encoding="utf-8"))
    register = sql.joinpath("register_ingested_file.sql").read_text(encoding="utf-8")
    record = sql.joinpath("record_import.sql").read_text(encoding="utf-8")
    inserted = 0
    for path in paths:
        signature = _file_signature(path)
        with path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()

        connection.begin()
        try:
            registered = connection.execute(register, [digest]).fetchone()
            count = 0
            if registered is not None:
                with closing(read_file(path, strict=False)) as events:
                    count = insert_events(connection, events)
                connection.execute(record, [str(path), count, digest])
            if _file_signature(path) != signature:
                raise OSError(f"Log file changed during ingestion: {path}")
        except BaseException:
            connection.rollback()
            raise
        connection.commit()
        inserted += count
    return inserted


def import_history(
    connection: duckdb.DuckDBPyConnection,
    *,
    source: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[tuple[datetime | None, str, int | None, str | None]]:
    """Return imports oldest first, preserving unknowns in digest-only databases."""
    start, end = _time_bounds(start, end)
    try:
        registry = connection.table("ingested_files")
    except duckdb.CatalogException:
        return []
    if "imported_at" not in registry.columns:
        if source is not None or start is not None or end is not None:
            return []
        rows = registry.order("sha256").fetchall()
        return [(None, digest, None, None) for (digest,) in rows]
    query = files("loglens").joinpath("sql/import_history.sql")
    return connection.execute(
        query.read_text(encoding="utf-8"), [source, source, start, start, end, end]
    ).fetchall()
