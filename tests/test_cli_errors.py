"""CLI exception ranking for ingested CLEF events."""

import json
import re

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402
from loglens.database import open_database  # noqa: E402


def test_errors_limits_ranked_groups_and_shows_an_original_exception(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "errors.clef").write_text(
        '{"@l":"Error","@x":"System.TimeoutException: Timeout"}\n'
        '{"@t":"2026-01-01T01:00:00Z","@l":"Error",'
        '"@x":"System.Exception: Order 42 missing\\n   at Orders.Load()"}\n'
        '{"@t":"2026-01-01T02:00:00Z","@l":"Fatal",'
        '"@x":"System.Exception: Order 99 missing"}\n'
        '{"@l":"Error"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0

    result = runner.invoke(app, ["errors", str(database), "--limit", "1"])

    assert result.exit_code == 0, result.output
    assert "System.Exception: Order <number> missing" in result.output
    assert "Occurrences: 2" in result.output
    assert "First seen: 2026-01-01T01:00:00+00:00" in result.output
    assert "Last seen: 2026-01-01T02:00:00+00:00" in result.output
    assert "System.Exception: Order 42 missing\n   at Orders.Load()" in result.output
    assert "System.TimeoutException" not in result.output

    result = runner.invoke(app, ["errors", str(database)])

    assert result.exit_code == 0, result.output
    assert result.output.index("System.Exception:") < result.output.index(
        "System.TimeoutException:"
    )


def test_errors_empty_database(tmp_path):
    database = tmp_path / "empty.duckdb"
    open_database(database).close()

    result = CliRunner().invoke(app, ["errors", str(database)])

    assert result.exit_code == 0, result.output
    assert result.output == "No exceptions.\n"


def test_errors_rejects_nonpositive_limit(tmp_path):
    database = tmp_path / "empty.duckdb"
    open_database(database).close()

    result = CliRunner().invoke(app, ["errors", str(database), "--limit", "0"])

    assert result.exit_code == 2, result.output
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--limit" in output


def test_errors_matches_exact_outer_type_before_limit(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "errors.clef").write_text(
        '{"@x":"App.ErrorExtended: Frequent"}\n' * 2
        + '{"@x":"Other.App.Error: Different namespace"}\n'
        '{"@x":"App.error: Different case"}\n'
        '{"@x":"App.Error: Selected"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0

    args = ["errors", str(database), "--type"]
    result = runner.invoke(app, [*args, "App.Error", "--limit", "1"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("App.Error: Selected\nOccurrences: 1\n")

    result = runner.invoke(app, [*args, "Error"])
    assert result.exit_code == 0, result.output
    assert result.output == "No exceptions.\n"


def test_errors_ranks_only_events_in_inclusive_time_range(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "errors.clef").write_text(
        '{"@t":"2026-01-01T00:00:00Z","@x":"App.Error: Global"}\n'
        '{"@t":"2026-01-01T01:00:00Z","@x":"App.Error: Local"}\n'
        '{"@t":"2026-01-01T01:30:00Z","@x":"App.Error: Global"}\n'
        '{"@t":"2026-01-01T02:00:00Z","@x":"App.Error: Local"}\n'
        '{"@t":"2026-01-01T03:00:00Z","@x":"App.Error: Global"}\n'
        '{"@x":"App.Error: Local"}\n'
        '{"@x":"App.Error: Global"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0
    args = ["errors", str(database), "--limit", "1"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.output.startswith("App.Error: Global\nOccurrences: 4\n")

    start, end = "2026-01-01T01:00:00Z", "2026-01-01T02:00:00Z"
    result = runner.invoke(app, [*args, "--start", start, "--end", end])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("App.Error: Local\nOccurrences: 2\n")
    assert "Global" not in result.output

    result = runner.invoke(app, [*args, "--start", end, "--end", start])
    assert result.exit_code == 2, result.output
    assert "start must be before or equal to end" in result.output


def test_errors_counts_occurrences_only_in_selected_period(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "errors.clef").write_text(
        '{"@t":"2026-01-01T00:00:00Z","@x":"App.Error: Timeout"}\n'
        '{"@t":"2026-01-01T01:00:00Z","@x":"App.Error: Order 42"}\n'
        '{"@t":"2026-01-01T01:30:00Z","@x":"App.Error: Timeout"}\n'
        '{"@t":"2026-01-01T02:00:00Z","@x":"App.Error: Order 99"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0
    args = [
        "errors",
        str(database),
        "--start",
        "2026-01-01T01:00:00Z",
        "--end",
        "2026-01-01T02:00:00Z",
        "--min-occurrences",
    ]

    result = runner.invoke(app, [*args, "2"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("App.Error: Order <number>\nOccurrences: 2\n")
    assert "Timeout" not in result.output

    result = runner.invoke(app, [*args, "3"])
    assert result.exit_code == 0, result.output
    assert result.output == "No exceptions.\n"
    assert runner.invoke(app, [*args, "0"]).exit_code == 2


def test_errors_json_preserves_multiline_message_and_original_example(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    example = 'App.Error: Błąd 42\r\nOpis "A"\r\n   at App.Run()'
    (logs / "errors.clef").write_text(
        json.dumps({"@x": example, "@t": "2026-01-01T01:00:00Z"}) + "\n"
        + json.dumps({"@x": example.replace("42", "99"), "@t": "2026-01-01T02:00:00Z"})
        + '\n{"@x":"Other.Error: Other"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    out = tmp_path / "errors.json"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0
    args = ["errors", str(database), "--out", str(out)]

    result = runner.invoke(app, [*args, "--limit", "1"])

    assert result.exit_code == 0, result.output
    assert result.output == ""
    assert json.loads(out.read_text(encoding="utf-8")) == [
        {
            "exception_type": "App.Error",
            "message": 'Błąd <number>\nOpis "A"',
            "count": 2,
            "first_seen": "2026-01-01T01:00:00+00:00",
            "last_seen": "2026-01-01T02:00:00+00:00",
            "example": example,
        }
    ]

    result = runner.invoke(app, [*args, "--min-occurrences", "3"])
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text(encoding="utf-8")) == []


def test_errors_filters_shared_groups_by_exact_source_before_counting(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    source = logs / "app.clef"
    source.write_text(
        '{"@x":"App.Error: Order 42"}\n'
        '{"@x":"App.Error: Order 43"}\n'
        '{"@x":"App.Timeout: Retry"}\n',
        encoding="utf-8",
    )
    (logs / "other-app.clef").write_text(
        '{"@x":"App.Error: Order 99"}\n{"@x":"App.Timeout: Retry"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0
    args = ["errors", str(database), "--source"]

    result = runner.invoke(app, [*args, str(source), "--min-occurrences", "2"])

    assert result.exit_code == 0, result.output
    assert "Occurrences: 2" in result.output
    assert "App.Error: Order <number>" in result.output
    assert "App.Timeout" not in result.output

    result = runner.invoke(app, [*args, source.name])
    assert result.exit_code == 0, result.output
    assert result.output == "No exceptions.\n"


def test_errors_counts_only_matching_correlation_id_before_min_occurrences(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "errors.clef").write_text(
        '{"CorrelationId":"req","@x":"App.Error: Order 1"}\n'
        '{"CorrelationId":"req","@x":"App.Error: Order 2"}\n'
        '{"CorrelationId":"req2","@x":"App.Error: Order 3"}\n'
        '{"@x":"App.Error: Order 4"}\n'
        '{"CorrelationId":"req","@x":"App.Timeout: Late"}\n'
        '{"CorrelationId":"REQ","@x":"App.Timeout: Late"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0

    args = ["errors", str(database), "--correlation-id", "req"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "App.Error: Order <number>\nOccurrences: 2\n" in result.output
    assert "App.Timeout: Late\nOccurrences: 1\n" in result.output

    result = runner.invoke(app, [*args, "--min-occurrences", "2"])
    assert result.exit_code == 0, result.output
    assert "App.Error: Order <number>\nOccurrences: 2\n" in result.output
    assert "App.Timeout" not in result.output
