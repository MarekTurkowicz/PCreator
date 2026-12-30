"""CLI request traces for ingested CLEF events."""

import json
from datetime import UTC, datetime
from functools import partial

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

from rich.text import Text  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402
from loglens.database import insert_events, open_database  # noqa: E402
from loglens.models import LogEvent  # noqa: E402


def test_trace_shows_matching_events_in_chronological_order(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "requests.clef").write_text(
        '{"@t":"2026-01-01T01:00:02Z","@l":"Warning",'
        '"@mt":"End {Request}","@m":"Ended request","CorrelationId":"42"}\n'
        '{"@t":"2026-01-01T01:00:01Z","@m":"Another request","CorrelationId":"420"}\n'
        '{"@mt":"Undated event","CorrelationId":"42"}\n'
        '{"@t":"2026-01-01T02:00:00+01:00",'
        '"@mt":"Started request","CorrelationId":"42"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    result = runner.invoke(app, ["trace", str(database), "42"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Timestamp\tLevel\tMessage",
        "2026-01-01T01:00:00+00:00\tInformation\tStarted request",
        "2026-01-01T01:00:02+00:00\tWarning\tEnded request",
        "-\tInformation\tUndated event",
    ]


def test_trace_reports_missing_request(tmp_path):
    database = tmp_path / "empty.duckdb"
    open_database(database).close()

    result = CliRunner().invoke(app, ["trace", str(database), "unknown"])

    assert result.exit_code == 0, result.output
    assert result.output == "No matching events.\n"


def test_trace_shows_source_and_marks_missing_fields(tmp_path):
    database = tmp_path / "events.duckdb"
    context = {"CorrelationId": "42"}
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(
                    message="Start",
                    properties=context,
                    source="app.clef",
                    line_number=7,
                ),
                LogEvent(message="End", properties=context),
            ],
        )

    result = CliRunner().invoke(app, ["trace", str(database), "42", "--show-source"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Timestamp\tLevel\tMessage\tSource\tLine",
        "-\tInformation\tStart\tapp.clef\t7",
        "-\tInformation\tEnd\t-\t-",
    ]


@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        (["--start", "2026-01-01T01:00:01+01:00"], ["1", "2", "3"]),
        (["--end", "2026-01-01T00:00:02Z"], ["0", "1", "2"]),
        (
            ["--start", "2026-01-01T00:00:01Z", "--end", "2026-01-01T00:00:02Z"],
            ["1", "2"],
        ),
    ],
)
def test_trace_includes_time_bounds_and_skips_undated_events(
    tmp_path, bounds, expected
):
    database = tmp_path / "events.duckdb"
    context = {"CorrelationId": "42"}
    events = [
        LogEvent(
            timestamp=datetime(2026, 1, 1, 0, 0, second, tzinfo=UTC),
            message=str(second),
            properties=context,
        )
        for second in reversed(range(4))
    ]
    events.append(LogEvent(message="Undated", properties=context))
    events.append(
        LogEvent(timestamp=events[1].timestamp, properties={"CorrelationId": "420"})
    )
    with open_database(database) as connection:
        insert_events(connection, events)

    result = CliRunner().invoke(app, ["trace", str(database), "42", *bounds])

    assert result.exit_code == 0, result.output
    assert [row.split("\t")[-1] for row in result.output.splitlines()[1:]] == expected


def test_trace_since_includes_boundary_and_preserves_elapsed(tmp_path, monkeypatch):
    from loglens import database

    now = datetime(2026, 1, 1, 2, tzinfo=UTC)
    monkeypatch.setattr(
        database, "filter_events", partial(database.filter_events, clock=lambda: now)
    )
    path = tmp_path / "events.duckdb"
    context = {"CorrelationId": "42"}
    with open_database(path) as connection:
        insert_events(
            connection,
            [
                LogEvent(
                    timestamp=now.replace(hour=0, minute=59, second=59),
                    properties=context,
                ),
                LogEvent(
                    timestamp=now.replace(hour=1),
                    message="Boundary",
                    properties=context,
                ),
                LogEvent(timestamp=now, message="Latest", properties=context),
                LogEvent(properties=context),
            ],
        )

    result = CliRunner().invoke(
        app, ["trace", str(path), "42", "--since", "1h", "--show-elapsed"]
    )

    assert result.exit_code == 0, result.output
    assert [row.split("\t")[-2:] for row in result.output.splitlines()[1:]] == [
        ["Boundary", "1000.000"],
        ["Latest", "3601000.000"],
    ]


def test_trace_rejects_since_with_start(tmp_path):
    path = tmp_path / "events.duckdb"
    open_database(path).close()

    result = CliRunner().invoke(
        app, ["trace", str(path), "42", "--since", "1h", "--start", "2026-01-01"]
    )

    assert result.exit_code == 2
    assert "since and start cannot be used together" in result.output


def test_trace_rejects_reversed_time_range(tmp_path):
    database = tmp_path / "events.duckdb"
    open_database(database).close()

    result = CliRunner().invoke(
        app,
        ["trace", str(database), "42", "--start", "2026-01-02", "--end", "2026-01-01"],
    )

    assert result.exit_code == 2
    assert "start must be before or equal to end" in result.output


@pytest.fixture
def trace_database(tmp_path):
    database = tmp_path / "events.duckdb"
    events = [
        LogEvent(
            timestamp=datetime(2026, 1, day, tzinfo=UTC),
            level=level,
            message=message,
            properties={"CorrelationId": request},
        )
        for day, level, request, message in [
            (1, "Error", "42", "before"),
            (2, "Warning", "42", "threshold"),
            (2, "Information", "42", "below"),
            (3, "Fatal", "420", "other"),
            (3, "Error", "42", "above"),
            (4, "Fatal", "42", "after"),
        ]
    ]
    with open_database(database) as connection:
        insert_events(connection, events)

    return database


def test_trace_combines_min_level_with_time_range_and_correlation_id(trace_database):
    database = trace_database
    result = CliRunner().invoke(
        app,
        [
            "trace", str(database), "42",
            "--start", "2026-01-02", "--end", "2026-01-03",
            "--min-level", "warning",
        ],
    )

    assert result.exit_code == 0, result.output
    assert [row.split("\t")[-1] for row in result.output.splitlines()[1:]] == [
        "threshold", "above"
    ]


def test_trace_exports_filtered_events_in_order_with_context(tmp_path):
    from loglens.clef import parse_line

    logs = tmp_path / "logs"
    logs.mkdir()
    source = logs / "requests.clef"
    lines = [
        '{"@t":"2026-01-01T00:00:02Z","@l":"Error","@m":"Błąd","@x":"Exception",'
        '"CorrelationId":"42","@@user":{"roles":["admin",null],"active":true}}',
        '{"@l":"Error","CorrelationId":"420"}',
        '{"@m":"Below threshold","CorrelationId":"42"}',
        '{"@l":"Warning","@m":"Undated","CorrelationId":"42"}',
        '{"@t":"2026-01-01T00:00:01Z","@l":"Warning","@mt":"Start {Id}",'
        '"CorrelationId":"42","Id":7}',
    ]
    source.write_text("\n".join(lines), encoding="utf-8")
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    out = tmp_path / "trace.clef"
    result = runner.invoke(
        app, ["trace", str(database), "42", "--min-level", "Warning", "--out", str(out)]
    )

    assert result.exit_code == 0, result.output
    assert result.output == ""
    exported = out.read_text(encoding="utf-8").splitlines()
    assert list(map(parse_line, exported)) == [parse_line(lines[i]) for i in (4, 0, 3)]
    assert [json.loads(line)["@loglens"] for line in exported] == [
        {"source": str(source), "line_number": number} for number in (5, 1, 4)
    ]


def test_trace_export_rejects_database_as_destination(tmp_path):
    database = tmp_path / "events.duckdb"
    open_database(database).close()
    original = database.read_bytes()
    result = CliRunner().invoke(
        app, ["trace", str(database), "42", "--out", str(database)]
    )
    assert result.exit_code == 2
    assert "Cannot overwrite the database" in result.output
    assert database.read_bytes() == original


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["--source", "logs/b.clef"], ["125.500"]),
        ([], ["0.000", "125.500", "125.500", "-"]),
        (["--min-level", "Warning"], ["125.500", "125.500", "-"]),
        (["--start", "2026-01-01T00:00:00.1Z"], ["125.500", "125.500"]),
        (["--min-level", "Error"], ["-"]),
    ],
)
def test_trace_elapsed_uses_request_start_before_filters(tmp_path, options, expected):
    database = tmp_path / "events.duckdb"
    context = {"CorrelationId": "42"}
    start = datetime(2026, 1, 1, tzinfo=UTC)
    tied = start.replace(microsecond=125500)
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(
                    timestamp=start.replace(year=2025),
                    properties={"CorrelationId": "420"},
                ),
                LogEvent(
                    timestamp=tied, level="Warning", message="A", properties=context
                ),
                LogEvent(timestamp=start, properties=context, source="other/b.clef"),
                LogEvent(
                    timestamp=tied,
                    level="Warning",
                    message="B",
                    properties=context,
                    source="logs/b.clef",
                ),
                LogEvent(level="Error", properties=context),
            ],
        )

    result = CliRunner().invoke(
        app, ["trace", str(database), "42", "--show-elapsed", *options]
    )

    assert result.exit_code == 0, result.output
    header, *rows = result.output.splitlines()
    assert header == "Timestamp\tLevel\tMessage\tElapsedMs"
    assert [row.split("\t")[-1] for row in rows] == expected


def test_trace_count_applies_all_filters(trace_database):
    database = trace_database
    args = [
        "trace", str(database), "42", "--count",
        "--start", "2026-01-02", "--end", "2026-01-03",
        "--min-level", "Warning",
    ]
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.output == "2\n"

    empty = runner.invoke(app, ["trace", str(database), "missing", "--count"])
    assert empty.exit_code == 0, empty.output
    assert empty.output == "0\n"


def test_trace_count_rejects_export(tmp_path, trace_database):
    database = trace_database
    out = tmp_path / "trace.clef"
    result = CliRunner().invoke(
        app, ["trace", str(database), "42", "--count", "--out", str(out)]
    )
    assert result.exit_code == 2
    assert "--count and --out" in Text.from_ansi(result.output).plain
    assert not out.exists()
