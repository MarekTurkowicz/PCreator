"""Compare endpoint statistics from a persisted CLEF sample."""

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402
from loglens.database import open_database  # noqa: E402

PERIODS = [
    "--baseline-start", "2026-01-01T01:00:00+01:00",
    "--baseline-end", "2026-01-01T23:59:59Z",
    "--current-start", "2026-01-02",
    "--current-end", "2026-01-02T23:59:59Z",
]


def test_compare_shows_regression_new_and_removed_endpoints(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "http.clef").write_text(
        '{"@t":"2026-01-01T00:00:00Z","RequestPath":"/api","Elapsed":10}\n'
        '{"@t":"2026-01-01T00:00:00Z","RequestPath":"/slow","Elapsed":10}\n'
        '{"@t":"2026-01-01T00:00:00Z","RequestPath":"/fast","Elapsed":40}\n'
        '{"@t":"2026-01-01T00:00:00Z","RequestPath":"/errors"}\n'
        '{"@t":"2026-01-01T23:59:59Z","RequestPath":"/old","Elapsed":20}\n'
        '{"@t":"2026-01-02T00:00:00Z","RequestPath":"/new"}\n'
        '{"@t":"2026-01-02T23:59:59Z","RequestPath":"/slow","Elapsed":20}\n'
        '{"@t":"2026-01-02T23:59:59Z","RequestPath":"/fast","Elapsed":20}\n'
        '{"@t":"2026-01-02T23:59:59Z","RequestPath":"/errors","@l":"Error"}\n'
        '{"@t":"2026-01-02T23:59:59Z","RequestPath":"/api","Elapsed":30,"@l":"Error"}\n'
        '{"@t":"2026-01-03T00:00:00Z","RequestPath":"/outside"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0

    result = runner.invoke(app, ["compare", str(database), *PERIODS])

    assert result.exit_code == 0, result.output
    rows = result.output.splitlines()
    assert "/api\tRegressed\tp95 (ms)\t10.00\t30.00\t+20.00\t+200.00%" in rows
    assert "/api\tRegressed\tError rate\t0.00%\t100.00%\t+100.00 pp\t-" in rows
    assert "/slow\tRegressed\tRequests\t1\t1\t+0\t+0.00%" in rows
    assert "/errors\tRegressed\tp95 (ms)\t-\t-\t-\t-" in rows
    assert "/fast\tNo regression\tp95 (ms)\t40.00\t20.00\t-20.00\t-50.00%" in rows
    assert "/new\tNew\tRequests\t0\t1\t+1\t-" in rows
    assert "/new\tNew\tp95 (ms)\t-\t-\t-\t-" in rows
    assert "/old\tRemoved\tRequests\t1\t0\t-1\t-100.00%" in rows
    assert "/old\tRemoved\tp95 (ms)\t20.00\t-\t-\t-" in rows
    assert "/outside" not in result.output


def test_compare_handles_empty_database(tmp_path):
    database = tmp_path / "empty.duckdb"
    open_database(database).close()

    result = CliRunner().invoke(app, ["compare", str(database), *PERIODS])

    assert result.exit_code == 0, result.output
    assert "No endpoints in either period." in result.output


@pytest.mark.parametrize(
    ("start", "message"),
    [
        ("yesterday", "Expected an ISO 8601 date or timestamp"),
        ("2026-01-03", "Start must be before or equal to end"),
    ],
)
def test_compare_rejects_invalid_current_start(tmp_path, start, message):
    database = tmp_path / "empty.duckdb"
    open_database(database).close()
    periods = [start if value == "2026-01-02" else value for value in PERIODS]

    result = CliRunner().invoke(app, ["compare", str(database), *periods])

    assert result.exit_code == 2
    assert message in result.output


@pytest.mark.parametrize(
    ("options", "code"),
    [
        (["--max-error-increase-pp", "10"], 0),
        (["--max-error-increase-pp", "9.99"], 3),
        (["--max-p95-increase-ms", "5"], 0),
        (["--max-p95-increase-ms", "5.01"], 0),
        (["--max-p95-increase-ms", "0"], 3),
        (["--max-error-increase-pp", "10", "--max-p95-increase-ms", "4.99"], 3),
    ],
)
def test_compare_ci_limits(tmp_path, options, code):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "http.clef").write_text(
        "".join(
            f'{{"@t":"2026-01-0{day}T12:00:00Z","RequestPath":"/api",'
            f'"Elapsed":{elapsed},"@l":"{level}"}}\n'
            for day, elapsed, errors in [(1, 10, 3), (2, 15, 4)]
            for level in ["Error"] * errors + ["Information"] * (10 - errors)
        ),
        encoding="utf-8",
    )
    database = str(tmp_path / "events.duckdb")
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), database]).exit_code == 0
    result = runner.invoke(app, ["compare", database, *PERIODS, *options])

    assert result.exit_code == code, result.output
    status = "Regressed" if code else "No regression"
    assert f"/api\t{status}\tp99 (ms)" in result.output


@pytest.mark.parametrize("value", ["-1", "nan", "inf"])
def test_compare_rejects_invalid_limit(tmp_path, value):
    database = tmp_path / "empty.duckdb"
    open_database(database).close()
    result = CliRunner().invoke(
        app, ["compare", str(database), *PERIODS, "--max-p95-increase-ms", value]
    )
    assert result.exit_code == 2
