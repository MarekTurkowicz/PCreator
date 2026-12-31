"""Command-line entry point for LogLens."""

import csv
import json
from datetime import datetime, timedelta, timezone
from enum import Enum
from importlib.resources import as_file, files
from io import StringIO
from math import isfinite
from pathlib import Path
from typing import Annotated

import typer

from loglens import __version__
from loglens.clef import (
    format_line,
    iter_log_lines,
    open_log_file,
    parse_line,
    read_files,
)
from loglens.discovery import find_log_files
from loglens.http import count_response_classes
from loglens.models import LogEvent

app = typer.Typer(help="Analyze Serilog CLEF logs.")
RecursiveOption = Annotated[
    bool, typer.Option("--recursive", help="Include log files in subdirectories.")
]


@app.callback()
def main() -> None:
    """Analyze Serilog CLEF logs."""


@app.command()
def version() -> None:
    """Print the installed LogLens version."""
    typer.echo(__version__)


@app.command()
def inspect(
    directory: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, readable=True)
    ],
    recursive: RecursiveOption = False,
) -> None:
    """Count valid and invalid CLEF events in a directory's log files."""
    valid = invalid = 0
    try:
        for path in find_log_files(directory, recursive=recursive):
            with open_log_file(path) as stream:
                for line in iter_log_lines(stream):
                    if line is None:
                        invalid += 1
                        continue
                    try:
                        parse_line(line)
                    except ValueError:
                        invalid += 1
                    else:
                        valid += 1
    except (OSError, UnicodeError) as error:
        typer.echo(f"Cannot inspect logs: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo(f"Valid events: {valid}")
    typer.echo(f"Invalid events: {invalid}")


@app.command()
def ingest(
    directory: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, readable=True)
    ],
    database: Annotated[Path, typer.Argument(help="Destination DuckDB file.")],
    recursive: RecursiveOption = False,
) -> None:
    """Append new log files by content, skipping malformed lines."""
    import duckdb

    from loglens.database import ingest_files, open_database

    try:
        paths = find_log_files(directory, recursive=recursive)
        with open_database(database) as connection:
            inserted = ingest_files(connection, paths)
    except (OSError, UnicodeError, duckdb.Error) as error:
        typer.echo(f"Cannot ingest logs: {error}", err=True)
        raise typer.Exit(code=1) from error

    typer.echo(f"Inserted events: {inserted}")


def _parse_timestamp(value: str) -> datetime:
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError as error:
        raise typer.BadParameter("Expected an ISO 8601 date or timestamp.") from error
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)
    return timestamp


@app.command()
def history(
    database: Annotated[
        Path, typer.Argument(exists=True, dir_okay=False, readable=True)
    ],
    start: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 import start."),
    ] = None,
    end: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 import end."),
    ] = None,
    source: Annotated[
        str | None,
        typer.Option("--source", help="Exact source path recorded at ingest."),
    ] = None,
    out: Annotated[
        Path | None, typer.Option(help="Write import history to a CSV file.")
    ] = None,
) -> None:
    """Show imported files and event counts. Missing data is blank in CSV."""
    import duckdb

    from loglens.database import import_history

    try:
        with duckdb.connect(str(database), read_only=True) as connection:
            rows = import_history(connection, source=source, start=start, end=end)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot read import history: {error}", err=True)
        raise typer.Exit(code=1) from error

    if out is not None:
        from loglens.report import write_report

        try:
            if out.exists() and out.samefile(database):
                raise typer.BadParameter(
                    "Cannot overwrite the database.", param_hint="--out"
                )
            buffer = StringIO(newline="")
            writer = csv.writer(buffer)
            writer.writerow(("imported_at", "sha256", "event_count", "file_path"))
            for stamp, digest, count, path in rows:
                when = stamp.astimezone(timezone.utc).isoformat() if stamp else ""
                writer.writerow((when, digest, count, path))
            write_report(out, buffer.getvalue())
        except (OSError, ValueError) as error:
            typer.echo(f"Cannot export import history: {error}", err=True)
            raise typer.Exit(code=1) from error
        return

    typer.echo("Imported (UTC)\tSHA-256\tEvents\tFile")
    for timestamp, digest, count, path in rows:
        when = timestamp.astimezone(timezone.utc).isoformat() if timestamp else "-"
        events = count if count is not None else "-"
        typer.echo(f"{when}\t{digest}\t{events}\t{path or '-'}")
    if not rows:
        typer.echo("No data.")


@app.command()
def stats(
    database: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True),
    ],
    start: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 start."),
    ] = None,
    end: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 end."),
    ] = None,
    by_method: Annotated[
        bool, typer.Option("--by-method", help="Group by HTTP method and request path.")
    ] = False,
    min_requests: Annotated[
        int, typer.Option(min=1, help="Minimum request count per endpoint.")
    ] = 1,
    sort_by_p95: Annotated[
        bool,
        typer.Option(
            "--sort-by-p95",
            help="Sort by descending p95, then name. Missing times come last.",
        ),
    ] = False,
) -> None:
    """Show levels, HTTP response classes and endpoint statistics."""
    import duckdb

    from loglens.database import (
        count_events_by_level,
        count_requests_by_endpoint,
        count_status_codes_by_endpoint,
        response_time_percentiles_by_endpoint,
        stats_database,
    )

    try:
        with stats_database(database, start=start, end=end) as connection:
            levels = count_events_by_level(connection)
            classes = count_response_classes(count_status_codes_by_endpoint(connection))
            endpoints = [
                (path, count, error_rate)
                for path, count, error_rate in count_requests_by_endpoint(
                    connection, by_method=by_method
                )
                if count >= min_requests
            ]
            durations = {
                path: values
                for path, *values in response_time_percentiles_by_endpoint(
                    connection, by_method=by_method
                )
            }
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot read statistics: {error}", err=True)
        raise typer.Exit(code=1) from error

    if sort_by_p95:
        endpoints.sort(
            key=lambda row: (
                -durations[row[0]][1] if row[0] in durations else float("inf"),
                row[0],
            )
        )

    typer.echo("Levels\nLevel\tEvents")
    for level, count in levels:
        typer.echo(f"{level}\t{count}")
    if not levels:
        typer.echo("No data.")

    typer.echo("\nHTTP response classes\nClass\tResponses")
    for number, count in classes.items():
        typer.echo(f"{number}xx\t{count}")

    typer.echo(
        "\nEndpoints\nEndpoint\tRequests\tError rate\tp50 (ms)\tp95 (ms)\tp99 (ms)"
    )
    for path, count, error_rate in endpoints:
        values = durations.get(path)
        percentiles = (
            "\t".join(f"{value:.2f}" for value in values) if values else "-\t-\t-"
        )
        typer.echo(f"{path}\t{count}\t{error_rate:.2%}\t{percentiles}")
    if not endpoints:
        typer.echo("No data.")


@app.command()
def compare(
    database: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True),
    ],
    baseline_start: Annotated[
        datetime, typer.Option(parser=_parse_timestamp, help="Baseline start.")
    ],
    baseline_end: Annotated[
        datetime, typer.Option(parser=_parse_timestamp, help="Baseline end.")
    ],
    current_start: Annotated[
        datetime, typer.Option(parser=_parse_timestamp, help="Current start.")
    ],
    current_end: Annotated[
        datetime, typer.Option(parser=_parse_timestamp, help="Current end.")
    ],
    max_error_increase_pp: Annotated[
        float | None,
        typer.Option(
            min=0, max=100, help="Allowed error rate rise in percentage points."
        ),
    ] = None,
    max_p95_increase_ms: Annotated[
        float | None, typer.Option(min=0, help="Allowed p95 rise in milliseconds.")
    ] = None,
) -> None:
    """Compare endpoints across two inclusive periods.

    Use ISO 8601 dates or timestamps. Dates mean midnight and omitted offsets
    mean UTC. By default, flag any error rate or p95 increase and exit 0.
    With limits, check only the specified metrics and exit 3 after printing
    the report if any endpoint exceeds a limit.
    """
    import duckdb

    from loglens.report import compare_periods

    for option, limit in (
        ("--max-error-increase-pp", max_error_increase_pp),
        ("--max-p95-increase-ms", max_p95_increase_ms),
    ):
        if limit is not None and not isfinite(limit):
            raise typer.BadParameter("Expected a finite number.", param_hint=option)

    for start_option, start, end in (
        ("--baseline-start", baseline_start, baseline_end),
        ("--current-start", current_start, current_end),
    ):
        if start > end:
            raise typer.BadParameter(
                "Start must be before or equal to end.", param_hint=start_option
            )

    try:
        with duckdb.connect(str(database), read_only=True) as connection:
            comparison = compare_periods(
                connection,
                baseline_start=baseline_start,
                baseline_end=baseline_end,
                current_start=current_start,
                current_end=current_end,
            )
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot compare endpoints: {error}", err=True)
        raise typer.Exit(code=1) from error

    if not comparison.endpoints:
        typer.echo("No endpoints in either period.")
        return

    ci = max_error_increase_pp is not None or max_p95_increase_ms is not None
    error_limit = (
        max_error_increase_pp / 100 if max_error_increase_pp is not None else None
    )
    if not ci:
        error_limit = max_p95_increase_ms = 0.0
    regressed = False
    typer.echo("Endpoint\tStatus\tMetric\tBaseline\tCurrent\tChange\tChange (%)")
    for endpoint in comparison.endpoints:
        if not endpoint.request_count.baseline:
            status = "New"
        elif not endpoint.request_count.current:
            status = "Removed"
        elif endpoint.error_rate.increase_exceeds(
            error_limit
        ) or endpoint.p95_ms.increase_exceeds(max_p95_increase_ms):
            regressed = True
            status = "Regressed"
        else:
            status = "No regression"

        for label, metric, spec in (
            ("Requests", endpoint.request_count, "d"),
            ("Error rate", endpoint.error_rate, ".2%"),
            ("p50 (ms)", endpoint.p50_ms, ".2f"),
            ("p95 (ms)", endpoint.p95_ms, ".2f"),
            ("p99 (ms)", endpoint.p99_ms, ".2f"),
        ):
            baseline, current = (
                "-" if value is None else format(value, spec)
                for value in (metric.baseline, metric.current)
            )
            absolute = metric.absolute_change
            difference = "-"
            if absolute is not None:
                if spec == ".2%":
                    difference = f"{absolute * 100:+.2f} pp"
                else:
                    difference = format(absolute, f"+{spec}")
            relative = metric.percent_change
            percent = "-" if relative is None else f"{relative:+.2f}%"
            typer.echo(
                f"{endpoint.path}\t{status}\t{label}\t{baseline}\t{current}"
                f"\t{difference}\t{percent}"
            )

    if ci and regressed:
        raise typer.Exit(code=3)


@app.command()
def anomalies(
    database: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True),
    ],
) -> None:
    """Show minute-long spikes using a baseline of up to five preceding minutes."""
    import duckdb

    from loglens.database import detect_error_spikes, detect_response_time_spikes

    bucket_size = timedelta(minutes=1)
    window_size = 5
    try:
        with duckdb.connect(str(database), read_only=True) as connection:
            errors = detect_error_spikes(
                connection, window_size=window_size, bucket_size=bucket_size
            )
            response_times = detect_response_time_spikes(
                connection, window_size=window_size, bucket_size=bucket_size
            )
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot read anomalies: {error}", err=True)
        raise typer.Exit(code=1) from error

    if not errors and not response_times:
        typer.echo("No anomalies.")
        return

    if errors:
        typer.echo("Error count spikes\nStart (UTC)\tEnd (UTC)\tErrors\tBaseline")
        for start, count, baseline in errors:
            end = start + bucket_size
            typer.echo(
                f"{start.isoformat()}\t{end.isoformat()}\t{count}\t{baseline:.2f}"
            )

    if response_times:
        if errors:
            typer.echo()
        typer.echo(
            "Response time spikes\n"
            "Start (UTC)\tEnd (UTC)\tEndpoint\tp95 (ms)\tBaseline (ms)"
        )
        for start, endpoint, p95, baseline in response_times:
            end = start + bucket_size
            typer.echo(
                f"{start.isoformat()}\t{end.isoformat()}\t{endpoint}\t"
                f"{p95:.2f}\t{baseline:.2f}"
            )


@app.command()
def slowest(
    database: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True),
    ],
    limit: Annotated[int, typer.Option(min=1, help="Maximum number of requests.")] = 10,
    path: Annotated[str | None, typer.Option(help="Exact request path.")] = None,
    method: Annotated[
        str | None, typer.Option(help="Exact HTTP method (case-sensitive).")
    ] = None,
    status: Annotated[
        int | None, typer.Option(min=100, max=599, help="Exact HTTP response code.")
    ] = None,
    min_ms: Annotated[float, typer.Option(min=0, help="Minimum duration (ms).")] = 0.0,
    start: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 start."),
    ] = None,
    end: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 end."),
    ] = None,
    show_correlation_id: Annotated[
        bool, typer.Option("--show-correlation-id", help="Show request CorrelationId.")
    ] = False,
    show_source: Annotated[
        bool, typer.Option("--show-source", help="Show source path and line number.")
    ] = False,
    out: Annotated[
        Path | None, typer.Option(help="Write ranked requests to a CSV file.")
    ] = None,
) -> None:
    """Show the slowest individual HTTP requests first."""
    import duckdb

    from loglens.database import slowest_requests

    try:
        with duckdb.connect(str(database), read_only=True) as connection:
            rows = slowest_requests(
                connection,
                limit=limit,
                show_source=show_source,
                show_correlation_id=show_correlation_id,
                path=path,
                method=method,
                status=status,
                min_ms=min_ms,
                start=start,
                end=end,
            )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot read HTTP requests: {error}", err=True)
        raise typer.Exit(code=1) from error

    if out is not None:
        from loglens.report import write_report

        try:
            if out.exists() and out.samefile(database):
                raise typer.BadParameter(
                    "Cannot overwrite the database.", param_hint="--out"
                )
            buffer = StringIO(newline="")
            writer = csv.writer(buffer)
            header = ["timestamp", "endpoint", "elapsed_ms"]
            if show_correlation_id:
                header.append("correlation_id")
            if show_source:
                header.extend(["source", "line_number"])
            writer.writerow(header)
            for stamp, endpoint, elapsed, *extra in rows:
                timestamp = stamp.astimezone(timezone.utc).isoformat() if stamp else ""
                writer.writerow((timestamp, endpoint, elapsed, *extra))
            write_report(out, buffer.getvalue())
        except (OSError, ValueError) as error:
            typer.echo(f"Cannot export HTTP requests: {error}", err=True)
            raise typer.Exit(code=1) from error
        return

    if not rows:
        typer.echo("No timed HTTP requests.")
        return

    suffix = "\tCorrelationId" if show_correlation_id else ""
    if show_source:
        suffix += "\tSource\tLine"
    typer.echo(f"Timestamp\tEndpoint\tElapsed (ms){suffix}")
    for stamp, endpoint, elapsed, *extra in rows:
        timestamp = stamp.astimezone(timezone.utc).isoformat() if stamp else "-"
        row = f"{timestamp}\t{endpoint}\t{elapsed}"
        if show_correlation_id:
            correlation_id, *extra = extra
            row += f"\t{correlation_id if correlation_id is not None else '-'}"
        if show_source:
            source, line = extra
            row += f"\t{source or '-'}\t{line if line is not None else '-'}"
        typer.echo(row)


@app.command()
def errors(
    database: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True),
    ],
    limit: Annotated[int, typer.Option(min=1, help="Maximum number of groups.")] = 10,
    min_occurrences: Annotated[
        int, typer.Option(min=1, help="Minimum occurrences per exception group.")
    ] = 1,
    exception_type: Annotated[
        str | None, typer.Option("--type", help="Match the exact outer exception type.")
    ] = None,
    correlation_id: Annotated[
        str | None, typer.Option(help="Match the exact request CorrelationId.")
    ] = None,
    source: Annotated[
        str | None,
        typer.Option("--source", help="Exact source path recorded at ingest.")
    ] = None,
    start: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 start."),
    ] = None,
    end: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 end."),
    ] = None,
    out: Annotated[
        Path | None, typer.Option(help="Write ranked exception groups to a JSON file.")
    ] = None,
) -> None:
    """Show the most frequent exception groups and an example per group."""
    import duckdb

    from loglens.database import filter_events
    from loglens.exceptions import group_exceptions, summarize_exception_groups

    try:
        with duckdb.connect(str(database), read_only=True) as connection:
            groups = group_exceptions(
                filter_events(
                    connection,
                    start=start,
                    end=end,
                    source=source,
                    context_key="CorrelationId" if correlation_id is not None else None,
                    context_value=correlation_id,
                ),
                exception_type=exception_type,
            )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot read exceptions: {error}", err=True)
        raise typer.Exit(code=1) from error

    groups = {
        signature: events
        for signature, events in groups.items()
        if len(events) >= min_occurrences
    }
    if out is not None:
        from loglens.exceptions import render_exception_groups_json
        from loglens.report import write_report

        try:
            if out.exists() and out.samefile(database):
                raise typer.BadParameter(
                    "Cannot overwrite the database.", param_hint="--out"
                )
            write_report(out, render_exception_groups_json(groups, limit=limit))
        except (OSError, ValueError) as error:
            typer.echo(f"Cannot export exceptions: {error}", err=True)
            raise typer.Exit(code=1) from error
        return

    if not groups:
        typer.echo("No exceptions.")
        return

    for summary in summarize_exception_groups(groups)[:limit]:
        exception_type, message = summary.signature
        signature = ": ".join(part for part in (exception_type, message) if part)
        first_seen = summary.first_seen.isoformat() if summary.first_seen else "-"
        last_seen = summary.last_seen.isoformat() if summary.last_seen else "-"
        example = groups[summary.signature][0].exception
        typer.echo(
            f"{signature}\nOccurrences: {summary.count}\n"
            f"First seen: {first_seen}\nLast seen: {last_seen}\n"
            f"Example:\n{example}\n"
        )


@app.command()
def trace(
    database: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True),
    ],
    correlation_id: Annotated[str, typer.Argument(help="Request CorrelationId.")],
    start: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 start."),
    ] = None,
    end: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 end."),
    ] = None,
    since: Annotated[
        str | None, typer.Option(help="Relative start, e.g. 2h. Replaces --start.")
    ] = None,
    min_level: Annotated[
        str | None, typer.Option(help="Minimum Serilog level, e.g. Warning.")
    ] = None,
    source: Annotated[
        str | None,
        typer.Option("--source", help="Exact source path recorded at ingest.")
    ] = None,
    show_exception: Annotated[
        bool, typer.Option("--show-exception", help="Show exception text on one line.")
    ] = False,
    show_source: Annotated[
        bool, typer.Option("--show-source", help="Show source path and line number.")
    ] = False,
    count: Annotated[
        bool, typer.Option("--count", help="Print only the number of matching events.")
    ] = False,
    show_elapsed: Annotated[
        bool,
        typer.Option(
            "--show-elapsed",
            help="Show ms since the request's first dated event (before filters).",
        ),
    ] = False,
    out: Annotated[
        Path | None, typer.Option(help="Write matching events to a CLEF file.")
    ] = None,
) -> None:
    """Show events for one request in chronological order."""
    import duckdb

    from loglens.database import filter_events

    if count and out is not None:
        raise typer.BadParameter("--count and --out cannot be used together.")

    _validate_event_output(database, out)

    try:
        with duckdb.connect(str(database), read_only=True) as connection:
            events = filter_events(
                connection,
                context_key="CorrelationId",
                context_value=correlation_id,
                start=start,
                end=end,
                since=since,
                min_level=min_level,
                source=source,
                count_only=count,
            )
            if isinstance(events, int):
                typer.echo(events)
                return

            request_start = events[0].timestamp if events else None
            if (
                show_elapsed
                and out is None
                and request_start is not None
                and any(v is not None for v in (start, since, min_level, source))
            ):
                first = filter_events(
                    connection,
                    context_key="CorrelationId",
                    context_value=correlation_id,
                    limit=1,
                )
                request_start = first[0].timestamp
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot read trace: {error}", err=True)
        raise typer.Exit(code=1) from error

    if show_elapsed and out is None:
        _show_events(
            events,
            show_source=show_source,
            show_exception=show_exception,
            show_elapsed=True,
            request_start=request_start,
        )
        return
    _output_events(events, out, show_source=show_source, show_exception=show_exception)


@app.command()
def search(
    database: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, readable=True),
    ],
    text: Annotated[
        str, typer.Argument(help="Literal text (case-sensitive by default).")
    ],
    has_exception: Annotated[
        bool, typer.Option("--has-exception", help="Require non-empty exception text.")
    ] = False,
    source: Annotated[
        str | None,
        typer.Option("--source", help="Exact source path recorded at ingest.")
    ] = None,
    count: Annotated[
        bool, typer.Option("--count", help="Count all matches, ignoring --limit.")
    ] = False,
    show_exception: Annotated[
        bool, typer.Option("--show-exception", help="Show exception text on one line.")
    ] = False,
    show_source: Annotated[
        bool, typer.Option("--show-source", help="Show source path and line number.")
    ] = False,
    show_correlation_id: Annotated[
        bool, typer.Option("--show-correlation-id", help="Show request CorrelationId.")
    ] = False,
    ignore_case: Annotated[
        bool, typer.Option("--ignore-case", help="Ignore case when matching text.")
    ] = False,
    limit: Annotated[int, typer.Option(min=1, help="Maximum number of results.")] = 100,
    start: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 start."),
    ] = None,
    end: Annotated[
        datetime | None,
        typer.Option(parser=_parse_timestamp, help="Inclusive ISO 8601 end."),
    ] = None,
    since: Annotated[
        str | None, typer.Option(help="Relative start, e.g. 2h. Replaces --start.")
    ] = None,
    min_level: Annotated[
        str | None, typer.Option(help="Minimum Serilog level, e.g. Warning.")
    ] = None,
    context_key: Annotated[
        str | None, typer.Option(help="Exact context property name.")
    ] = None,
    context_value: Annotated[
        str | None, typer.Option(help="Exact context property value as JSON.")
    ] = None,
    out: Annotated[
        Path | None, typer.Option(help="Write matching events to a CLEF file.")
    ] = None,
) -> None:
    """Search log messages and exceptions in chronological order."""
    import duckdb

    from loglens.database import filter_events

    if count and out is not None:
        raise typer.BadParameter("--count and --out cannot be used together.")

    _validate_event_output(database, out)

    if (context_key is None) != (context_value is None):
        raise typer.BadParameter(
            "--context-key and --context-value must be used together."
        )

    value = None
    if context_value is not None:
        try:
            value = json.loads(context_value)
            json.dumps(value, allow_nan=False)
        except ValueError as error:
            raise typer.BadParameter(
                "Expected a valid JSON value.", param_hint="--context-value"
            ) from error

    try:
        with duckdb.connect(str(database), read_only=True) as connection:
            events = filter_events(
                connection,
                start=start,
                end=end,
                since=since,
                min_level=min_level,
                context_key=context_key,
                context_value=value,
                message_contains=text,
                has_exception=has_exception,
                ignore_case=ignore_case,
                source=source,
                limit=limit,
                count_only=count,
            )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    except (OSError, duckdb.Error) as error:
        typer.echo(f"Cannot search events: {error}", err=True)
        raise typer.Exit(code=1) from error

    if isinstance(events, int):
        typer.echo(events)
        return

    _output_events(
        events,
        out,
        show_source=show_source,
        show_exception=show_exception,
        show_correlation_id=show_correlation_id,
    )


def _validate_event_output(database: Path, out: Path | None) -> None:
    if out is not None and out.resolve() == database.resolve():
        raise typer.BadParameter("Cannot overwrite the database.", param_hint="--out")


def _output_events(
    events: list[LogEvent],
    out: Path | None,
    *,
    show_source: bool,
    show_exception: bool,
    show_correlation_id: bool = False,
) -> None:
    if out is None:
        _show_events(
            events,
            show_source=show_source,
            show_exception=show_exception,
            show_correlation_id=show_correlation_id,
        )
        return

    from loglens.report import write_report

    try:
        write_report(out, "".join(format_line(event) + "\n" for event in events))
    except (OSError, ValueError) as error:
        typer.echo(f"Cannot export events: {error}", err=True)
        raise typer.Exit(code=1) from error


def _show_events(
    events: list[LogEvent],
    *,
    show_source: bool = False,
    show_exception: bool,
    show_correlation_id: bool = False,
    show_elapsed: bool = False,
    request_start: datetime | None = None,
) -> None:
    if not events:
        typer.echo("No matching events.")
        return

    header = "Timestamp\tLevel\tMessage"
    if show_source:
        header += "\tSource\tLine"
    if show_correlation_id:
        header += "\tCorrelationId"
    if show_elapsed:
        header += "\tElapsedMs"
    if show_exception:
        header += "\tException"
    typer.echo(header)
    for event in events:
        timestamp = event.timestamp.isoformat() if event.timestamp is not None else "-"
        message = event.message if event.message is not None else event.message_template
        row = f"{timestamp}\t{event.level}\t{message}"
        if show_source:
            line = event.line_number if event.line_number is not None else "-"
            row += f"\t{event.source or '-'}\t{line}"
        if show_correlation_id:
            correlation_id = event.properties.get("CorrelationId")
            row += f"\t{correlation_id if correlation_id is not None else '-'}"
        if show_elapsed:
            elapsed = "-"
            if event.timestamp is not None and request_start is not None:
                delta = event.timestamp - request_start
                elapsed = f"{delta / timedelta(milliseconds=1):.3f}"
            row += f"\t{elapsed}"
        if show_exception:
            exception = event.exception or "-"
            exception = (
                exception.replace("\r", r"\r").replace("\n", r"\n").replace("\t", r"\t")
            )
            row += f"\t{exception}"
        typer.echo(row)


class ReportFormat(str, Enum):
    MARKDOWN = "markdown"
    HTML = "html"
    CSV = "csv"
    JSON = "json"


@app.command()
def report(
    directory: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, readable=True)
    ],
    since: Annotated[
        str | None, typer.Option(help="Include events since a relative time, e.g. 2h.")
    ] = None,
    out: Annotated[
        Path | None, typer.Option(dir_okay=False, help="Write the report to this file.")
    ] = None,
    output_format: Annotated[
        ReportFormat | None,
        typer.Option(
            "--format",
            case_sensitive=False,
            help="Override the extension. Defaults to Markdown without an extension.",
        ),
    ] = None,
    mask_properties: Annotated[
        list[str] | None,
        typer.Option(
            "--mask-property",
            help="Mask RequestPath or Elapsed in the export. Repeatable.",
        ),
    ] = None,
    recursive: RecursiveOption = False,
) -> None:
    """Generate a Markdown, HTML, CSV, or JSON report from a directory's CLEF logs."""
    _generate_report(
        directory,
        since=since,
        out=out,
        output_format=output_format,
        mask_properties=mask_properties,
        recursive=recursive,
    )


@app.command()
def demo(
    out: Annotated[
        Path | None, typer.Option(dir_okay=False, help="Write the report to this file.")
    ] = None,
) -> None:
    """Analyze the bundled Serilog sample and generate a report."""
    with as_file(files("loglens").joinpath("samples")) as directory:
        _generate_report(directory, out=out)


def _generate_report(
    directory: Path,
    *,
    out: Path | None,
    since: str | None = None,
    output_format: ReportFormat | None = None,
    mask_properties: list[str] | None = None,
    recursive: bool = False,
) -> None:
    import duckdb

    from loglens.database import create_schema, insert_events
    from loglens.report import (
        build_report,
        render_csv,
        render_html,
        render_json,
        render_markdown,
        write_report,
    )

    extension = out.suffix.lower() if out is not None else ""
    if output_format is None:
        output_format = {
            "": ReportFormat.MARKDOWN,
            ".md": ReportFormat.MARKDOWN,
            ".markdown": ReportFormat.MARKDOWN,
            ".html": ReportFormat.HTML,
            ".htm": ReportFormat.HTML,
            ".csv": ReportFormat.CSV,
            ".json": ReportFormat.JSON,
        }.get(extension)
        if output_format is None:
            raise typer.BadParameter(
                f"Unsupported report extension {extension!r}. Specify --format.",
                param_hint="--out",
            )

    render = {
        ReportFormat.MARKDOWN: render_markdown,
        ReportFormat.HTML: render_html,
        ReportFormat.CSV: render_csv,
        ReportFormat.JSON: render_json,
    }[output_format]

    try:
        paths = find_log_files(directory, recursive=recursive)
        if output_format is ReportFormat.JSON and out and extension == ".json":
            destination_parent = out.parent.resolve()
            paths = [
                path for path in paths
                if path.name != out.name or path.parent.resolve() != destination_parent
            ]
        with duckdb.connect() as connection:
            create_schema(connection)
            insert_events(connection, read_files(paths, strict=False))
            content = render(
                build_report(connection, since=since),
                mask_properties=set(mask_properties or ()),
            )
        if out is not None:
            write_report(out, content)
        else:
            typer.echo(content, nl=False)
    except (OSError, ValueError, duckdb.Error) as error:
        typer.echo(f"Cannot generate report: {error}", err=True)
        raise typer.Exit(code=1) from error
