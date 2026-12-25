"""CLI request traces for ingested CLEF events."""

from datetime import UTC, datetime

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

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


def test_trace_rejects_reversed_time_range(tmp_path):
    database = tmp_path / "events.duckdb"
    open_database(database).close()

    result = CliRunner().invoke(
        app,
        ["trace", str(database), "42", "--start", "2026-01-02", "--end", "2026-01-01"],
    )

    assert result.exit_code == 2
    assert "start must be before or equal to end" in result.output


def test_trace_combines_min_level_with_time_range_and_correlation_id(tmp_path):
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
