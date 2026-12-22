"""CLI statistics summarize a persisted CLEF sample."""

import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("typer")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402
from loglens.database import open_database  # noqa: E402


def test_stats_displays_ingested_sample(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "http.clef").write_text(
        '{"RequestPath":"/api","Elapsed":10}\n'
        '{"@l":"Error","RequestPath":"/api","Elapsed":30}\n'
        '{"@l":"Warning","RequestPath":"/health"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(logs), str(database)]).exit_code == 0

    result = runner.invoke(app, ["stats", str(database)])

    assert result.exit_code == 0, result.output
    assert result.output == (
        "Levels\nLevel\tEvents\nError\t1\nInformation\t1\nWarning\t1\n"
        "\nHTTP response classes\nClass\tResponses\n"
        "1xx\t0\n2xx\t0\n3xx\t0\n4xx\t0\n5xx\t0\n"
        "\nEndpoints\nEndpoint\tRequests\tError rate\tp50 (ms)\tp95 (ms)\tp99 (ms)\n"
        "/api\t2\t50.00%\t20.00\t29.00\t29.80\n"
        "/health\t1\t0.00%\t-\t-\t-\n"
    )


def test_stats_empty_database(tmp_path):
    database = tmp_path / "empty.duckdb"
    open_database(database).close()

    result = CliRunner().invoke(app, ["stats", str(database)])

    assert result.exit_code == 0, result.output
    assert "Level\tEvents\n" in result.output
    assert "Endpoint\tRequests\tError rate" in result.output
    assert result.output.count("No data.") == 2


def test_stats_rejects_missing_database_without_creating_it(tmp_path):
    database = tmp_path / "missing.duckdb"

    result = CliRunner().invoke(app, ["stats", str(database)])

    assert result.exit_code == 2
    assert not database.exists()


def test_stats_reports_invalid_database(tmp_path):
    database = tmp_path / "invalid.duckdb"
    database.write_text("invalid", encoding="utf-8")

    result = CliRunner().invoke(app, ["stats", str(database)])

    assert result.exit_code == 1
    assert "Cannot read statistics:" in result.output
    assert database.read_text(encoding="utf-8") == "invalid"


def test_stats_groups_requests_and_durations_by_method_on_demand(tmp_path):
    (tmp_path / "requests.clef").write_text(
        '{"RequestMethod":"GET","RequestPath":"/api","Elapsed":10}\n'
        '{"RequestMethod":"GET","RequestPath":"/api","Elapsed":20}\n'
        '{"RequestMethod":"POST","RequestPath":"/api","Elapsed":90,"@l":"Error"}\n'
        '{"RequestPath":"/api"}\n'
        '{"RequestMethod":"GET","RequestPath":"  "}\n',
        encoding="utf-8",
    )
    database = str(tmp_path / "events.duckdb")
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(tmp_path), database]).exit_code == 0

    default = runner.invoke(app, ["stats", database])
    assert default.exit_code == 0, default.output
    assert "/api\t4\t25.00%\t20.00" in default.output

    grouped = runner.invoke(app, ["stats", database, "--by-method"])
    assert grouped.exit_code == 0, grouped.output
    assert grouped.output.splitlines()[-3:] == [
        "? /api\t1\t0.00%\t-\t-\t-",
        "GET /api\t2\t0.00%\t15.00\t19.50\t19.90",
        "POST /api\t1\t100.00%\t90.00\t90.00\t90.00",
    ]


def test_stats_http_class_boundaries(tmp_path):
    codes = [99, 100, 199, 200, 299, 300, 399, 400, 499, 500, 599, 600]
    (tmp_path / "requests.clef").write_text(
        "".join(f'{{"RequestPath":"/api","StatusCode":{code}}}\n' for code in codes)
        + '{"RequestPath":"/health","StatusCode":200}\n'
        + '{"RequestPath":"/health","StatusCode":200}\n'
        + '{"RequestPath":"/api","StatusCode":"500"}\n',
        encoding="utf-8",
    )
    database = str(tmp_path / "events.duckdb")
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(tmp_path), database]).exit_code == 0

    result = runner.invoke(app, ["stats", database])

    assert result.exit_code == 0, result.output
    assert (
        "HTTP response classes\nClass\tResponses\n"
        "1xx\t2\n2xx\t4\n3xx\t2\n4xx\t2\n5xx\t2\n"
    ) in result.output


def test_stats_filters_every_section_by_inclusive_time_range(tmp_path):
    (tmp_path / "requests.clef").write_text(
        '{"@t":"2025-01-01","RequestPath":"/early","StatusCode":301}\n'
        '{"@t":"2025-01-02","RequestPath":"/api","StatusCode":200,"Elapsed":10}\n'
        '{"@t":"2025-01-03","@l":"Error","RequestPath":"/api","StatusCode":500,"Elapsed":30}\n'
        '{"@t":"2025-01-04","RequestPath":"/api","StatusCode":204,"Elapsed":90}\n'
        '{"@l":"Fatal","RequestPath":"/unknown","StatusCode":400}\n',
        encoding="utf-8",
    )
    database = str(tmp_path / "events.duckdb")
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(tmp_path), database]).exit_code == 0
    args = ["stats", database, "--by-method"]
    start = ["--start", "2025-01-02T01:00:00+01:00"]
    end = ["--end", "2025-01-03"]

    result = runner.invoke(app, args + start + end)
    assert result.exit_code == 0, result.output
    assert result.output == (
        "Levels\nLevel\tEvents\nError\t1\nInformation\t1\n"
        "\nHTTP response classes\nClass\tResponses\n"
        "1xx\t0\n2xx\t1\n3xx\t0\n4xx\t0\n5xx\t1\n"
        "\nEndpoints\nEndpoint\tRequests\tError rate\tp50 (ms)\tp95 (ms)\tp99 (ms)\n"
        "? /api\t2\t50.00%\t20.00\t29.00\t29.80\n"
    )
    for bounds, expected in [(start, "? /api\t3"), (end, "? /early\t1")]:
        result = runner.invoke(app, args + bounds)
        assert result.exit_code == 0, result.output
        assert expected in result.output
        assert "/unknown" not in result.output


def test_stats_rejects_reversed_period(tmp_path):
    database = tmp_path / "events.duckdb"
    open_database(database).close()
    result = CliRunner().invoke(
        app, ["stats", str(database), "--start", "2025-01-02", "--end", "2025-01-01"]
    )
    assert result.exit_code == 2
    assert "start must be before or equal to end" in result.output


def test_stats_min_requests_applies_after_grouping(tmp_path):
    (tmp_path / "requests.clef").write_text(
        '{"RequestMethod":"GET","RequestPath":"/api","Elapsed":10}\n'
        '{"RequestMethod":"GET","RequestPath":"/api"}\n'
        '{"RequestMethod":"POST","RequestPath":"/api","StatusCode":500,"@l":"Error"}\n',
        encoding="utf-8",
    )
    database = str(tmp_path / "events.duckdb")
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(tmp_path), database]).exit_code == 0
    args = ["stats", database, "--min-requests"]

    combined = runner.invoke(app, [*args, "3"])
    assert combined.exit_code == 0, combined.output
    assert "/api\t3\t33.33%" in combined.output

    grouped = runner.invoke(app, [*args, "2", "--by-method"])
    assert grouped.exit_code == 0, grouped.output
    assert "GET /api\t2\t0.00%\t10.00" in grouped.output
    assert "POST /api" not in grouped.output
    assert "Error\t1" in grouped.output
    assert "5xx\t1" in grouped.output

    empty = runner.invoke(app, [*args, "3", "--by-method"])
    assert empty.exit_code == 0, empty.output
    assert empty.output.endswith("No data.\n")
    assert runner.invoke(app, [*args, "0"]).exit_code == 2


def test_stats_sorts_by_descending_p95_then_name_with_missing_times_last(tmp_path):
    (tmp_path / "requests.clef").write_text(
        '{"RequestPath":"/absent"}\n'
        '{"RequestPath":"/beta","Elapsed":0}\n'
        '{"RequestPath":"/beta","Elapsed":100}\n'
        '{"RequestPath":"/alpha","Elapsed":95}\n'
        '{"RequestPath":"/slow","Elapsed":97}\n'
        '{"RequestPath":"/zero","Elapsed":0}\n',
        encoding="utf-8",
    )
    database = str(tmp_path / "events.duckdb")
    runner = CliRunner()
    assert runner.invoke(app, ["ingest", str(tmp_path), database]).exit_code == 0

    result = runner.invoke(app, ["stats", database, "--sort-by-p95"])

    assert result.exit_code == 0, result.output
    rows = [
        line.split("\t") for line in result.output.splitlines() if line.startswith("/")
    ]
    assert [(row[0], row[4]) for row in rows] == [
        ("/slow", "97.00"),
        ("/alpha", "95.00"),
        ("/beta", "95.00"),
        ("/zero", "0.00"),
        ("/absent", "-"),
    ]
