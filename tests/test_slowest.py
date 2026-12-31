"""Individual HTTP requests ranked by response time."""

from datetime import datetime, timezone

import pytest

pytest.importorskip("typer")
pytest.importorskip("duckdb")

from rich.text import Text  # noqa: E402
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


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["--start", "2026-01-02", "--end", "2026-01-03"], [3, 2]),
        (["--start", "2026-01-02T01:00:00+01:00"], [4, 3, 2]),
        (["--end", "2026-01-03"], [1, 3, 2]),
        (["--start", "2026-01-02", "--end", "2026-01-02"], [2]),
    ],
)
def test_slowest_filters_inclusive_dates_before_limit(tmp_path, options, expected):
    database = tmp_path / "requests.db"
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(
                    timestamp=(
                        datetime(2026, 1, day, tzinfo=timezone.utc) if day else None
                    ),
                    properties={"RequestPath": f"/{day}", "Elapsed": elapsed},
                )
                for day, elapsed in enumerate([100, 40, 10, 20, 50])
            ],
        )

    result = CliRunner().invoke(
        app, ["slowest", str(database), *options, "--limit", str(len(expected))]
    )
    assert result.exit_code == 0
    endpoints = [row.split("\t")[1] for row in result.stdout.splitlines()[1:]]
    assert endpoints == [f"? /{day}" for day in expected]


def test_slowest_rejects_reversed_dates(tmp_path):
    database = tmp_path / "requests.db"
    with open_database(database):
        pass
    result = CliRunner().invoke(
        app, ["slowest", str(database), "--start", "2026-01-03", "--end", "2026-01-02"]
    )
    assert result.exit_code == 2
    assert "start must be before or equal to end" in result.output


@pytest.mark.parametrize("code", [100, 599])
def test_slowest_filters_integer_status_before_limit(tmp_path, code):
    database = tmp_path / "requests.db"
    events = [
        LogEvent(properties={"RequestPath": "/missing", "Elapsed": 90}),
        *[
            LogEvent(
                properties={"RequestPath": "/a", "Elapsed": ms, "StatusCode": value}
            )
            for value, ms in [(200, 80), (str(code), 70), (float(code), 60), (code, 50)]
        ],
    ]
    with open_database(database) as connection:
        insert_events(connection, events)
        assert len(slowest_requests(connection)) == len(events)

    result = CliRunner().invoke(
        app, ["slowest", str(database), "--status", str(code), "--limit", "1"]
    )
    assert result.exit_code == 0
    assert result.stdout.splitlines()[1:] == ["-\t? /a\t50.0"]


@pytest.mark.parametrize("code", ["99", "600", "200.5", "abc"])
def test_slowest_rejects_invalid_status(tmp_path, code):
    database = tmp_path / "requests.db"
    with open_database(database):
        pass
    result = CliRunner().invoke(app, ["slowest", str(database), "--status", code])
    assert result.exit_code == 2
    assert "--status" in Text.from_ansi(result.output).plain


def test_slowest_show_source_in_table_and_csv(tmp_path):
    database = tmp_path / "requests.db"
    out = tmp_path / "requests.csv"
    with open_database(database) as connection:
        insert_events(connection, [
            LogEvent(properties={"RequestPath": "/unknown", "Elapsed": 1}),
            LogEvent(
                source="logs/a,b.clef",
                line_number=7,
                properties={"RequestPath": "/known", "Elapsed": 2},
            ),
        ])

    args = ["slowest", str(database), "--show-source"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        "Timestamp\tEndpoint\tElapsed (ms)\tSource\tLine",
        "-\t? /known\t2.0\tlogs/a,b.clef\t7",
        "-\t? /unknown\t1.0\t-\t-",
    ]

    result = CliRunner().invoke(app, [*args, "--out", str(out)])
    assert result.exit_code == 0
    assert out.read_text(encoding="utf-8").splitlines() == [
        "timestamp,endpoint,elapsed_ms,source,line_number",
        ',? /known,2.0,"logs/a,b.clef",7',
        ",? /unknown,1.0,,",
    ]


@pytest.mark.parametrize("show_source", [False, True])
def test_slowest_correlation_id_in_table_and_csv(tmp_path, show_source):
    database = tmp_path / "requests.db"
    out = tmp_path / "requests.csv"
    with open_database(database) as connection:
        insert_events(
            connection,
            [
                LogEvent(
                    properties={
                        "RequestPath": "/a",
                        "Elapsed": 3,
                        "CorrelationId": "id,1",
                    },
                    source="a.clef",
                    line_number=7,
                ),
                LogEvent(
                    properties={
                        "RequestPath": "/b",
                        "Elapsed": 2,
                        "CorrelationId": None,
                    }
                ),
                LogEvent(properties={"RequestPath": "/c", "Elapsed": 1}),
            ],
        )

    args = ["slowest", str(database), "--show-correlation-id"]
    if show_source:
        args.append("--show-source")
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        "Timestamp\tEndpoint\tElapsed (ms)\tCorrelationId"
        + ("\tSource\tLine" if show_source else ""),
        "-\t? /a\t3.0\tid,1" + ("\ta.clef\t7" if show_source else ""),
        "-\t? /b\t2.0\t-" + ("\t-\t-" if show_source else ""),
        "-\t? /c\t1.0\t-" + ("\t-\t-" if show_source else ""),
    ]

    result = CliRunner().invoke(app, [*args, "--out", str(out)])
    assert result.exit_code == 0
    assert out.read_text(encoding="utf-8").splitlines() == [
        "timestamp,endpoint,elapsed_ms,correlation_id"
        + (",source,line_number" if show_source else ""),
        ',? /a,3.0,"id,1"' + (",a.clef,7" if show_source else ""),
        ",? /b,2.0," + (",," if show_source else ""),
        ",? /c,1.0," + (",," if show_source else ""),
    ]
