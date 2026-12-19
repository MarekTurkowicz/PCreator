"""Individual HTTP requests ranked by response time."""

from datetime import datetime, timezone

import pytest

pytest.importorskip("typer")
pytest.importorskip("duckdb")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402
from loglens.database import insert_events, open_database, slowest_requests  # noqa: E402
from loglens.models import LogEvent  # noqa: E402


def test_slowest_preserves_ties_and_limits_after_sorting(tmp_path):
    database = tmp_path / "requests.db"
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    events = [
        LogEvent(properties={"RequestPath": "/fast", "Elapsed": 0}),
        LogEvent(properties={"RequestPath": "/z", "Elapsed": 20}),
        LogEvent(properties={"RequestPath": "/a", "Elapsed": 20}),
        LogEvent(
            timestamp=stamp,
            properties={"RequestMethod": "GET", "RequestPath": "/a", "Elapsed": 20},
        ),
        LogEvent(properties={"RequestPath": "/slow", "Elapsed": 42.5}),
    ]
    with open_database(database) as connection:
        insert_events(connection, events)
        assert slowest_requests(connection) == [
            (None, "? /slow", 42.5),
            (stamp, "GET /a", 20),
            (None, "? /a", 20),
            (None, "? /z", 20),
            (None, "? /fast", 0),
        ]

    result = CliRunner().invoke(app, ["slowest", str(database), "--limit", "2"])
    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        "Timestamp\tEndpoint\tElapsed (ms)",
        "-\t? /slow\t42.5",
        "2026-01-01T00:00:00+00:00\tGET /a\t20.0",
    ]


def test_slowest_skips_missing_and_invalid_measurements(tmp_path):
    database = tmp_path / "requests.db"
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(properties={"RequestPath": "/missing"}),
                LogEvent(properties={"RequestPath": "/negative", "Elapsed": -1}),
                LogEvent(properties={"RequestPath": "/string", "Elapsed": "100"}),
                LogEvent(properties={"Elapsed": 200}),
            ],
        )

    result = CliRunner().invoke(app, ["slowest", str(database)])
    assert result.exit_code == 0
    assert result.stdout.strip() == "No timed HTTP requests."


def test_slowest_combines_exact_path_and_inclusive_duration_before_limit(tmp_path):
    database = tmp_path / "requests.db"
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(properties={"RequestPath": "/other", "Elapsed": 200}),
                LogEvent(properties={"RequestPath": "/items/1", "Elapsed": 100}),
                LogEvent(properties={"RequestPath": "/items", "Elapsed": 12.4}),
                LogEvent(properties={"RequestPath": "/items", "Elapsed": 12.5}),
            ],
        )

    result = CliRunner().invoke(
        app,
        [
            "slowest",
            str(database),
            "--path",
            "/items",
            "--min-ms",
            "12.5",
            "--limit",
            "2",
        ],
    )
    assert result.exit_code == 0
    assert result.stdout.splitlines()[1:] == ["-\t? /items\t12.5"]


def test_slowest_csv_quotes_endpoint_and_respects_limit(tmp_path):
    database = tmp_path / "requests.db"
    out = tmp_path / "requests.csv"
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(properties={"RequestPath": "/fast", "Elapsed": 1}),
                LogEvent(
                    timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    properties={
                        "RequestMethod": "GET",
                        "RequestPath": '/łódź,"a"',
                        "Elapsed": 2.5,
                    },
                ),
            ],
        )

    result = CliRunner().invoke(
        app, ["slowest", str(database), "--limit", "1", "--out", str(out)]
    )
    assert result.exit_code == 0
    assert result.stdout == ""
    assert out.read_text(encoding="utf-8") == (
        "timestamp,endpoint,elapsed_ms\n"
        '2026-01-01T00:00:00+00:00,"GET /łódź,""a""",2.5\n'
    )


def test_slowest_csv_empty_has_only_header(tmp_path):
    database = tmp_path / "requests.db"
    out = tmp_path / "requests.csv"
    with open_database(database):
        pass

    result = CliRunner().invoke(app, ["slowest", str(database), "--out", str(out)])
    assert result.exit_code == 0
    assert result.stdout == ""
    assert out.read_text(encoding="utf-8") == "timestamp,endpoint,elapsed_ms\n"


def test_slowest_csv_rejects_overwriting_database(tmp_path):
    database = tmp_path / "requests.db"
    with open_database(database):
        pass

    result = CliRunner().invoke(app, ["slowest", str(database), "--out", str(database)])
    assert result.exit_code == 2
    with open_database(database) as connection:
        assert slowest_requests(connection) == []


def test_slowest_filters_exact_method_and_path_before_limit(tmp_path):
    database = tmp_path / "requests.db"
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(properties={"RequestPath": "/items", "Elapsed": 100}),
                *[
                    LogEvent(
                        properties={
                            "RequestPath": path,
                            "RequestMethod": method,
                            "Elapsed": ms,
                        }
                    )
                    for method, path, ms in [
                        ("GET", "/other", 90),
                        ("POST", "/items", 80),
                        ("GETX", "/items", 70),
                        ("get", "/items", 60),
                        ("GET", "/items", 50),
                    ]
                ],
            ],
        )

    result = CliRunner().invoke(
        app,
        [
            "slowest",
            str(database),
            "--method",
            "GET",
            "--path",
            "/items",
            "--limit",
            "1",
        ],
    )
    assert result.exit_code == 0
    assert result.stdout.splitlines()[1:] == ["-\tGET /items\t50.0"]
