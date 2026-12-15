"""Build and render reports from the existing log statistics."""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from io import StringIO
from math import isclose
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from loglens.exceptions import ExceptionGroupSummary, rank_exception_groups
from loglens.models import LogEvent

if TYPE_CHECKING:
    import duckdb

_MARKDOWN_CELL_ESCAPES = str.maketrans({char: f"\\{char}" for char in "\\|`<>&[]*_~"})
_ANOMALY_BUCKET_SIZE = timedelta(minutes=1)
_ANOMALY_WINDOW_SIZE = 5


def write_report(path: Path, content: str) -> None:
    """Write the complete report before atomically replacing the destination."""
    temporary = NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False
    )
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(content)
        temporary_path.replace(path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class EndpointStats:
    """Request count, error fraction, and optional latency percentiles in ms."""

    path: str
    request_count: int
    error_rate: float
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


@dataclass(frozen=True)
class Report:
    """Log statistics for a single selection of events."""

    total_events: int
    level_counts: tuple[tuple[str, int], ...]
    endpoints: tuple[EndpointStats, ...]
    errors_by_time: tuple[tuple[datetime, int], ...]
    exception_groups: tuple[ExceptionGroupSummary, ...]
    error_spikes: tuple[tuple[datetime, int, float], ...] = ()
    response_time_spikes: tuple[tuple[datetime, str, float, float], ...] = ()
    status_codes: tuple[tuple[str, int, int], ...] = ()


@dataclass(frozen=True)
class MetricChange:
    """Compare baseline and current values in the metric's original units."""

    baseline: int | float | None
    current: int | float | None

    @property
    def absolute_change(self) -> int | float | None:
        """Return the signed difference, or None if either value is missing."""
        if self.baseline is None or self.current is None:
            return None
        return self.current - self.baseline

    def increase_exceeds(self, limit: float | None) -> bool:
        """Ignore disabled limits, missing data and roundoff at the boundary."""
        change = self.absolute_change
        return (
            limit is not None
            and change is not None
            and change > limit
            and not isclose(change, limit, rel_tol=1e-12)
        )

    @property
    def percent_change(self) -> float | None:
        """Return the change in percent when a nonzero baseline is available."""
        difference = self.absolute_change
        if not self.baseline or difference is None:
            return None
        return difference / self.baseline * 100


@dataclass(frozen=True)
class EndpointComparison:
    path: str
    request_count: MetricChange
    error_rate: MetricChange
    p50_ms: MetricChange
    p95_ms: MetricChange
    p99_ms: MetricChange


@dataclass(frozen=True)
class PeriodComparison:
    total_events: MetricChange
    level_counts: tuple[tuple[str, MetricChange], ...]
    endpoints: tuple[EndpointComparison, ...]


def compare_periods(
    connection: duckdb.DuckDBPyConnection,
    *,
    baseline_start: datetime,
    baseline_end: datetime,
    current_start: datetime,
    current_end: datetime,
) -> PeriodComparison:
    """Compare two inclusive ranges using the time semantics of filter_events.

    Include levels and endpoints present in either range, sorted by name.
    Use zero for absent counts and None for unavailable error rates and latencies.
    """
    baseline_levels, baseline_endpoints = _summarize_period(
        connection, baseline_start, baseline_end
    )
    current_levels, current_endpoints = _summarize_period(
        connection, current_start, current_end
    )

    endpoints = []
    for path in sorted(baseline_endpoints.keys() | current_endpoints.keys()):
        missing = EndpointStats(path, 0, 0.0, None, None, None)
        baseline = baseline_endpoints.get(path, missing)
        current = current_endpoints.get(path, missing)
        endpoints.append(
            EndpointComparison(
                path=path,
                request_count=MetricChange(
                    baseline.request_count, current.request_count
                ),
                error_rate=MetricChange(
                    baseline.error_rate if baseline.request_count else None,
                    current.error_rate if current.request_count else None,
                ),
                p50_ms=MetricChange(baseline.p50_ms, current.p50_ms),
                p95_ms=MetricChange(baseline.p95_ms, current.p95_ms),
                p99_ms=MetricChange(baseline.p99_ms, current.p99_ms),
            )
        )

    return PeriodComparison(
        total_events=MetricChange(
            sum(baseline_levels.values()), sum(current_levels.values())
        ),
        level_counts=tuple(
            (
                level,
                MetricChange(
                    baseline_levels.get(level, 0), current_levels.get(level, 0)
                ),
            )
            for level in sorted(baseline_levels.keys() | current_levels.keys())
        ),
        endpoints=tuple(endpoints),
    )


def build_report(
    connection: duckdb.DuckDBPyConnection,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    since: str | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Report:
    """Summarize an inclusive range, using the time semantics of filter_events.

    Error counts use one-minute UTC buckets with zeros between error buckets.
    A bounded selection is copied to a private in-memory database so all
    aggregates use the same events.
    """
    from loglens.database import filter_events

    events = filter_events(connection, start=start, end=end, since=since, clock=clock)
    exception_groups = tuple(rank_exception_groups(events))
    if start is None and end is None and since is None:
        return _summarize(connection, exception_groups)

    with _scoped_database(events) as scoped:
        return _summarize(scoped, exception_groups)


@contextmanager
def _scoped_database(events: Iterable[LogEvent]) -> Iterator[duckdb.DuckDBPyConnection]:
    import duckdb

    from loglens.database import create_schema, insert_events

    with duckdb.connect() as scoped:
        create_schema(scoped)
        insert_events(scoped, events)
        yield scoped


def _summarize_endpoints(
    connection: duckdb.DuckDBPyConnection,
) -> tuple[EndpointStats, ...]:
    from loglens.database import (
        count_requests_by_endpoint,
        response_time_percentiles_by_endpoint,
    )

    durations = {
        path: (p50, p95, p99)
        for path, p50, p95, p99 in response_time_percentiles_by_endpoint(connection)
    }
    return tuple(
        EndpointStats(
            path, count, float(rate), *durations.get(path, (None, None, None))
        )
        for path, count, rate in count_requests_by_endpoint(connection)
    )


def _summarize_period(
    connection: duckdb.DuckDBPyConnection, start: datetime, end: datetime
) -> tuple[dict[str, int], dict[str, EndpointStats]]:
    from loglens.database import count_events_by_level, filter_events

    with _scoped_database(filter_events(connection, start=start, end=end)) as scoped:
        return (
            dict(count_events_by_level(scoped)),
            {stats.path: stats for stats in _summarize_endpoints(scoped)},
        )


def _summarize(
    connection: duckdb.DuckDBPyConnection,
    exception_groups: tuple[ExceptionGroupSummary, ...],
) -> Report:
    from loglens.database import (
        count_errors_by_time,
        count_events_by_level,
        count_status_codes_by_endpoint,
        detect_error_spikes,
        detect_response_time_spikes,
    )

    level_counts = tuple(count_events_by_level(connection))
    return Report(
        total_events=sum(count for _, count in level_counts),
        level_counts=level_counts,
        endpoints=_summarize_endpoints(connection),
        status_codes=tuple(count_status_codes_by_endpoint(connection)),
        errors_by_time=tuple(count_errors_by_time(connection, fill_gaps=True)),
        exception_groups=exception_groups,
        error_spikes=tuple(
            detect_error_spikes(
                connection,
                window_size=_ANOMALY_WINDOW_SIZE,
                bucket_size=_ANOMALY_BUCKET_SIZE,
            )
        ),
        response_time_spikes=tuple(
            detect_response_time_spikes(
                connection,
                window_size=_ANOMALY_WINDOW_SIZE,
                bucket_size=_ANOMALY_BUCKET_SIZE,
            )
        ),
    )


def _anomaly_interval(start: datetime) -> tuple[str, str]:
    return start.isoformat(), (start + _ANOMALY_BUCKET_SIZE).isoformat()


def _mask_property[T](value: T, name: str, mask_properties: Collection[str]) -> T | str:
    return "REDACTED" if name in mask_properties else value


_STATUS_HEADERS = ("Endpoint", "Status code", "Requests")


def _status_rows(
    report: Report, mask_properties: Collection[str],
) -> Iterable[tuple[str, str, str]]:
    for path, code, count in report.status_codes:
        yield (
            _mask_property(path, "RequestPath", mask_properties),
            str(_mask_property(code, "StatusCode", mask_properties)),
            str(count),
        )


def _anomaly_tables(
    report: Report, mask_properties: Collection[str],
) -> Iterable[tuple[str, tuple[str, ...], Iterable[tuple[str, ...]]]]:
    interval_headers = ("Start (UTC)", "End (UTC)")
    if report.error_spikes:
        yield (
            "Error count spikes",
            (*interval_headers, "Errors", "Baseline"),
            (
                (*_anomaly_interval(start), str(count), f"{baseline:.2f}")
                for start, count, baseline in report.error_spikes
            ),
        )
    if report.response_time_spikes:
        yield (
            "Response time spikes",
            (*interval_headers, "Endpoint", "p95 (ms)", "Baseline (ms)"),
            (
                (
                    *_anomaly_interval(start),
                    _mask_property(path, "RequestPath", mask_properties),
                    _mask_property(f"{p95:.2f}", "Elapsed", mask_properties),
                    _mask_property(f"{baseline:.2f}", "Elapsed", mask_properties),
                )
                for start, path, p95, baseline in report.response_time_spikes
            ),
        )


def _escape_markdown_cell(value: str) -> str:
    return " ".join(value.splitlines()).translate(_MARKDOWN_CELL_ESCAPES)


def render_markdown(report: Report, *, mask_properties: Collection[str] = ()) -> str:
    """Render the event summary, endpoint metrics, and anomalies as Markdown."""
    lines = ["# LogLens report", "", "## Summary", ""]
    lines.extend([f"Total events: {report.total_events}", ""])
    if report.level_counts:
        lines.extend(["| Level | Events |", "| --- | ---: |"])
        lines.extend(
            f"| {_escape_markdown_cell(level)} | {count} |"
            for level, count in report.level_counts
        )
    else:
        lines.append("No events.")

    lines.extend(["", "## Endpoints", ""])
    if report.endpoints:
        lines.extend([
            "| Endpoint | Requests | Error rate | p50 (ms) | p95 (ms) | p99 (ms) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for endpoint in report.endpoints:
            path = _escape_markdown_cell(
                _mask_property(endpoint.path, "RequestPath", mask_properties)
            )
            percentiles = " | ".join(
                _mask_property(
                    "-" if value is None else f"{value:.2f}", "Elapsed", mask_properties
                )
                for value in (endpoint.p50_ms, endpoint.p95_ms, endpoint.p99_ms)
            )
            lines.append(
                f"| {path} | {endpoint.request_count} | "
                f"{endpoint.error_rate:.2%} | {percentiles} |"
            )
    else:
        lines.append("No endpoint data.")

    lines.extend(["", "## HTTP status codes", ""])
    if report.status_codes:
        lines.append("| " + " | ".join(_STATUS_HEADERS) + " |")
        lines.append("| --- | ---: | ---: |")
        for path, code, count in _status_rows(report, mask_properties):
            lines.append(f"| {_escape_markdown_cell(path)} | {code} | {count} |")
    else:
        lines.append("No HTTP status codes.")

    lines.extend(["", "## Anomalies"])
    if not report.error_spikes and not report.response_time_spikes:
        lines.extend(["", "No anomalies."])
    for title, headers, rows in _anomaly_tables(report, mask_properties):
        lines.extend([
            "",
            f"### {title}",
            "",
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
        ])
        lines.extend(
            "| " + " | ".join(_escape_markdown_cell(value) for value in row) + " |"
            for row in rows
        )

    return "\n".join(lines) + "\n"


def render_csv(report: Report, *, mask_properties: Collection[str] = ()) -> str:
    """Render endpoint statistics as CSV with fractional error rates."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        ("endpoint", "request_count", "error_rate", "p50_ms", "p95_ms", "p99_ms")
    )
    writer.writerows(
        (
            _mask_property(endpoint.path, "RequestPath", mask_properties),
            endpoint.request_count,
            endpoint.error_rate,
            _mask_property(endpoint.p50_ms, "Elapsed", mask_properties),
            _mask_property(endpoint.p95_ms, "Elapsed", mask_properties),
            _mask_property(endpoint.p99_ms, "Elapsed", mask_properties),
        )
        for endpoint in report.endpoints
    )
    return output.getvalue()


def render_json(report: Report, *, mask_properties: Collection[str] = ()) -> str:
    """Render all report sections with named fields and ISO 8601 timestamps."""
    payload = {
        "total_events": report.total_events,
        "level_counts": [
            {"level": level, "count": count} for level, count in report.level_counts
        ],
        "endpoints": [
            {
                "path": _mask_property(endpoint.path, "RequestPath", mask_properties),
                "request_count": endpoint.request_count,
                "error_rate": endpoint.error_rate,
                "p50_ms": _mask_property(endpoint.p50_ms, "Elapsed", mask_properties),
                "p95_ms": _mask_property(endpoint.p95_ms, "Elapsed", mask_properties),
                "p99_ms": _mask_property(endpoint.p99_ms, "Elapsed", mask_properties),
            }
            for endpoint in report.endpoints
        ],
        "errors_by_time": [
            {"start": start.isoformat(), "count": count}
            for start, count in report.errors_by_time
        ],
        "exception_groups": [
            {
                "exception_type": group.signature[0],
                "message": group.signature[1],
                "count": group.count,
                "first_seen": (
                    group.first_seen.isoformat() if group.first_seen else None
                ),
                "last_seen": group.last_seen.isoformat() if group.last_seen else None,
            }
            for group in report.exception_groups
        ],
        "error_spikes": [
            {
                "start": start.isoformat(),
                "end": (start + _ANOMALY_BUCKET_SIZE).isoformat(),
                "count": count,
                "baseline": baseline,
            }
            for start, count, baseline in report.error_spikes
        ],
        "response_time_spikes": [
            {
                "start": start.isoformat(),
                "end": (start + _ANOMALY_BUCKET_SIZE).isoformat(),
                "path": _mask_property(path, "RequestPath", mask_properties),
                "p95_ms": _mask_property(p95, "Elapsed", mask_properties),
                "baseline_ms": _mask_property(baseline, "Elapsed", mask_properties),
            }
            for start, path, p95, baseline in report.response_time_spikes
        ],
    }
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def _html_table(headers: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> list[str]:
    header = "".join(f'<th scope="col">{escape(label)}</th>' for label in headers)
    lines = ["<table>", f"<thead><tr>{header}</tr></thead>", "<tbody>"]
    for row in rows:
        cells = "".join(f"<td>{escape(value)}</td>" for value in row)
        lines.append(f"<tr>{cells}</tr>")
    lines.extend(["</tbody>", "</table>"])
    return lines


def render_html(report: Report, *, mask_properties: Collection[str] = ()) -> str:
    """Render the event summary, endpoint metrics, and anomalies as standalone HTML."""
    lines = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>LogLens report</title>",
        "</head>",
        "<body>",
        "<h1>LogLens report</h1>",
        "<h2>Summary</h2>",
        f"<p>Total events: {report.total_events:d}</p>",
    ]
    if report.level_counts:
        rows = ((level, str(count)) for level, count in report.level_counts)
        lines.extend(_html_table(("Level", "Events"), rows))
    else:
        lines.append("<p>No events.</p>")

    lines.append("<h2>Endpoints</h2>")
    if report.endpoints:
        endpoint_rows = []
        for endpoint in report.endpoints:
            percentiles = tuple(
                _mask_property(
                    "-" if value is None else f"{value:.2f}", "Elapsed", mask_properties
                )
                for value in (endpoint.p50_ms, endpoint.p95_ms, endpoint.p99_ms)
            )
            endpoint_rows.append((
                _mask_property(endpoint.path, "RequestPath", mask_properties),
                str(endpoint.request_count),
                f"{endpoint.error_rate:.2%}",
                *percentiles,
            ))
        headers = (
            "Endpoint", "Requests", "Error rate", "p50 (ms)", "p95 (ms)", "p99 (ms)"
        )
        lines.extend(_html_table(headers, endpoint_rows))
    else:
        lines.append("<p>No endpoint data.</p>")

    lines.append("<h2>HTTP status codes</h2>")
    if report.status_codes:
        rows = _status_rows(report, mask_properties)
        lines.extend(_html_table(_STATUS_HEADERS, rows))
    else:
        lines.append("<p>No HTTP status codes.</p>")

    lines.append("<h2>Anomalies</h2>")
    if not report.error_spikes and not report.response_time_spikes:
        lines.append("<p>No anomalies.</p>")
    for title, headers, rows in _anomaly_tables(report, mask_properties):
        lines.append(f"<h3>{escape(title)}</h3>")
        lines.extend(_html_table(headers, rows))

    lines.extend(["</body>", "</html>"])
    return "\n".join(lines) + "\n"
