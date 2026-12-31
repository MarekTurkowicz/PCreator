"""Search ingested CLEF messages through the CLI."""

import json

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402
from loglens.database import open_database  # noqa: E402


def test_search_matches_literal_message_text_before_applying_limit(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    fragment = "100%_ [a.b] O'Reilly"
    events = [
        {"@t": "2026-01-01T00:00:04Z", "@m": f"Later {fragment}"},
        {"@t": "2026-01-01T00:00:00Z", "@m": "100xxxZ [a.b] O'Reilly"},
        {"@t": "2026-01-01T00:00:01Z", "@mt": fragment, "@m": "Rendered text"},
        {"@t": "2026-01-01T00:00:02Z", "@mt": f"First {fragment}"},
        {"@t": "2026-01-01T00:00:03Z", "@m": fragment.lower()},
    ]
    (logs / "messages.clef").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    args = ["search", str(database), fragment]
    full = runner.invoke(app, args)
    assert full.exit_code == 0, full.output
    assert full.output.splitlines() == [
        "Timestamp\tLevel\tMessage",
        f"2026-01-01T00:00:02+00:00\tInformation\tFirst {fragment}",
        f"2026-01-01T00:00:04+00:00\tInformation\tLater {fragment}",
    ]

    limited = runner.invoke(app, [*args, "--limit", "1"])
    assert limited.exit_code == 0, limited.output
    assert limited.output.splitlines() == full.output.splitlines()[:2]

    missing = runner.invoke(app, ["search", str(database), "missing"])
    assert missing.exit_code == 0, missing.output
    assert missing.output == "No matching events.\n"

    invalid = runner.invoke(app, [*args, "--limit", "0"])
    assert invalid.exit_code == 2, invalid.output


def test_search_combines_time_level_context_and_text_before_limit(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    events = [
        ("2026-01-01T00:00:00Z", "Error", "request too early", 500),
        ("2026-01-01T00:00:01Z", "Information", "request low level", 500),
        ("2026-01-01T00:00:01Z", "Error", "request string status", "500"),
        ("2026-01-01T00:00:01Z", "Error", "unrelated message", 500),
        ("2026-01-01T00:00:01Z", "Error", "request failed", 500),
        ("2026-01-01T00:00:02Z", "Fatal", "request fatal", 500),
        ("2026-01-01T00:00:03Z", "Error", "request too late", 500),
    ]
    (logs / "messages.clef").write_text(
        "".join(
            json.dumps({"@t": ts, "@l": level, "@m": message, "http.status": status})
            + "\n"
            for ts, level, message, status in events
        ),
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    args = [
        "search",
        str(database),
        "request",
        "--start",
        "2026-01-01T01:00:01+01:00",
        "--end",
        "2026-01-01T00:00:02Z",
        "--min-level",
        "error",
        "--context-key",
        "http.status",
        "--context-value",
        "500",
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Timestamp\tLevel\tMessage",
        "2026-01-01T00:00:01+00:00\tError\trequest failed",
        "2026-01-01T00:00:02+00:00\tFatal\trequest fatal",
    ]

    limited = runner.invoke(app, [*args, "--limit", "1"])
    assert limited.exit_code == 0, limited.output
    assert limited.output.splitlines() == result.output.splitlines()[:2]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--start", "yesterday"], "Expected an ISO 8601 date or timestamp"),
        (["--start", "2026-02-01", "--end", "2026-01-01"], "start must be before"),
        (["--start", "2026-01-01", "--since", "2h"], "cannot be used together"),
        (["--since", "today"], "since must be a positive integer"),
        (["--min-level", "unknown"], "must be a standard Serilog level"),
        (["--context-key", "status"], "must be used together"),
        (["--context-value", "null"], "must be used together"),
        (["--context-key", "status", "--context-value", "bad"], "valid JSON"),
    ],
)
def test_search_rejects_invalid_filters(tmp_path, options, message):
    database = tmp_path / "events.duckdb"
    with open_database(database):
        pass

    result = CliRunner().invoke(app, ["search", str(database), "request", *options])
    assert result.exit_code == 2, result.output
    assert message in " ".join(result.output.split())


def test_search_exports_matching_events_as_readable_clef(tmp_path):
    from loglens.clef import parse_line

    logs = tmp_path / "logs"
    logs.mkdir()
    source = logs / "messages.clef"
    events = [
        {"@m": "unrelated"},
        {
            "@t": "2026-01-01T02:00:00.123456+02:00",
            "@l": "Error",
            "@mt": "Błąd {Id}",
            "@m": "Błąd 42",
            "@x": "Exception\n  at Example",
            "Id": 42,
            "@@m": {"nested": [False, None, "ż"]},
        },
        {"@t": "2026-01-02T00:00:00Z", "@mt": "Błąd szablonu"},
        {"@m": "Błąd poza limitem"},
    ]
    lines = [json.dumps(event) for event in events]
    source.write_text("\n".join(lines), encoding="utf-8")
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    out = tmp_path / "results.clef"
    args = ["search", str(database), "Błąd", "--limit", "2", "--out"]
    result = runner.invoke(app, [*args, str(out)])
    assert result.exit_code == 0, result.output
    assert result.output == ""
    exported = out.read_text(encoding="utf-8").splitlines()
    assert list(map(parse_line, exported)) == list(map(parse_line, lines[1:3]))
    assert json.loads(exported[0])["@loglens"] == {
        "source": str(source),
        "line_number": 2,
    }

    empty = runner.invoke(app, ["search", str(database), "missing", "--out", str(out)])
    assert empty.exit_code == 0, empty.output
    assert out.read_bytes() == b""

    overwrite = runner.invoke(app, [*args, str(database)])
    assert overwrite.exit_code == 2, overwrite.output


def test_search_ignore_case_matches_literal_polish_text(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "events.clef").write_text(
        '{"@m":"BŁĄD abc"}\n'
        '{"@mt":"BŁĄD %_ szablon"}\n'
        '{"@m":"Błąd %_ komunikat"}\n',
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    args = ["search", str(database), "błąd %_"]
    exact = runner.invoke(app, args)
    assert exact.exit_code == 0, exact.output
    assert exact.output == "No matching events.\n"

    result = runner.invoke(app, [*args, "--ignore-case"])
    assert result.exit_code == 0, result.output
    assert "BŁĄD %_ szablon" in result.output
    assert "Błąd %_ komunikat" in result.output
    assert "BŁĄD abc" not in result.output


def test_search_distinguishes_same_filename_by_source_path(tmp_path):
    logs = tmp_path / "logs"
    for index, folder in enumerate(("first", "O'Reilly")):
        directory = logs / folder
        directory.mkdir(parents=True)
        event = {"@t": f"2026-01-01T00:00:0{index}Z", "@m": f"Found in {folder}"}
        (directory / "app.clef").write_text(json.dumps(event) + "\n", encoding="utf-8")

    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database), "--recursive"])
    assert ingest.exit_code == 0, ingest.output

    args = ["search", str(database), "Found", "--source"]
    for folder in ("first", "O'Reilly"):
        source = logs / folder / "app.clef"
        result = runner.invoke(app, [*args, str(source)])
        assert result.exit_code == 0, result.output
        assert [line.split("\t")[-1] for line in result.output.splitlines()[1:]] == [
            f"Found in {folder}"
        ]

    basename = runner.invoke(app, [*args, "app.clef"])
    assert basename.exit_code == 0, basename.output
    assert basename.output == "No matching events.\n"


@pytest.mark.parametrize(
    ("source", "line_number", "location"),
    [
        ("logs/app.clef", 7, "logs/app.clef\t7"),
        ("logs/app.clef", None, "logs/app.clef\t-"),
        (None, 7, "-\t7"),
        (None, None, "-\t-"),
    ],
)
def test_search_shows_optional_source_columns(tmp_path, source, line_number, location):
    from loglens.database import insert_events
    from loglens.models import LogEvent

    database = tmp_path / "events.duckdb"
    event = LogEvent(message="Found", source=source, line_number=line_number)
    with open_database(database) as connection:
        insert_events(connection, [event])

    args = ["search", str(database), "Found", "--show-source"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Timestamp\tLevel\tMessage\tSource\tLine",
        f"-\tInformation\tFound\t{location}",
    ]


def test_search_count_empty_database(tmp_path):
    database = tmp_path / "empty.duckdb"
    with open_database(database):
        pass

    result = CliRunner().invoke(app, ["search", str(database), "missing", "--count"])
    assert result.exit_code == 0, result.output
    assert result.output == "0\n"


def test_search_count_filters_events_before_ignoring_limit(tmp_path):
    database = tmp_path / "events.duckdb"
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "messages.clef").write_text(
        '{"@m":"error error","@l":"Warning"}\n'
        '{"@mt":"ERROR","@l":"Error"}\n'
        '{"@m":"error"}\n'
        '{"@m":"other","@l":"Fatal"}\n',
        encoding="utf-8",
    )
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    result = runner.invoke(app, [
        "search", str(database), "error", "--count", "--limit", "1",
        "--ignore-case", "--min-level", "Warning",
    ])
    assert result.exit_code == 0, result.output
    assert result.output == "2\n"


def test_search_count_rejects_clef_export(tmp_path):
    database = tmp_path / "empty.duckdb"
    with open_database(database):
        pass
    out = tmp_path / "matches.clef"
    result = CliRunner().invoke(
        app, ["search", str(database), "text", "--count", "--out", str(out)]
    )
    assert result.exit_code == 2
    assert not out.exists()


@pytest.mark.parametrize(
    ("properties", "expected"),
    [({"CorrelationId": "r-42"}, "r-42"), ({}, "-"), ({"CorrelationId": None}, "-")],
)
def test_search_shows_optional_correlation_id(tmp_path, properties, expected):
    from loglens.database import insert_events
    from loglens.models import LogEvent

    database = tmp_path / "events.duckdb"
    with open_database(database) as connection:
        insert_events(connection, [LogEvent(message="Found", properties=properties)])

    args = ["search", str(database), "Found"]
    runner = CliRunner()
    default = runner.invoke(app, args)
    assert default.exit_code == 0, default.output
    assert default.output == "Timestamp\tLevel\tMessage\n-\tInformation\tFound\n"

    result = runner.invoke(app, [*args, "--show-correlation-id"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Timestamp\tLevel\tMessage\tCorrelationId",
        f"-\tInformation\tFound\t{expected}",
    ]


def test_search_matches_exception_and_counts_each_event_once(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    events = [
        {"@m": "Failed", "@x": "Exception\n  at Worker.Run()"},
        {"@m": "Worker stopped", "@x": "Worker failed in Worker.Run()"},
        {"@m": "Retry", "@x": "worker unavailable"},
    ]
    (logs / "errors.clef").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    args = ["search", str(database), "Worker"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    messages = [row.split("\t")[-1] for row in result.output.splitlines()[1:]]
    assert sorted(messages) == ["Failed", "Worker stopped"]

    count = runner.invoke(app, [*args, "--ignore-case", "--count"])
    assert count.exit_code == 0, count.output
    assert count.output == "3\n"


@pytest.mark.parametrize(
    ("command", "options", "extra_header", "extra_value"),
    [
        ("search", ["--show-correlation-id"], "\tCorrelationId", "\treq"),
        ("trace", [], "", ""),
        ("trace", ["--show-elapsed"], "\tElapsedMs", "\t-"),
    ],
)
def test_show_exception_keeps_one_row_per_event(
    tmp_path, command, options, extra_header, extra_value
):
    logs = tmp_path / "logs"
    logs.mkdir()
    event = {"@m": "req", "CorrelationId": "req"}
    error = {**event, "@x": "Błąd\r\n\tat Run()\nend"}
    (logs / "events.clef").write_text(
        json.dumps(error) + "\n" + json.dumps(event) + "\n", encoding="utf-8"
    )
    database = str(tmp_path / "events.duckdb")
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), database])
    assert ingest.exit_code == 0, ingest.output

    args = [command, database, "req", *options]
    default = runner.invoke(app, args)
    assert default.exit_code == 0, default.output
    assert "Błąd" not in default.output

    result = runner.invoke(app, [*args, "--show-exception"])
    assert result.exit_code == 0, result.output
    row = f"-\tInformation\treq{extra_value}\t"
    header, *rows = result.output.splitlines()
    assert header == f"Timestamp\tLevel\tMessage{extra_header}\tException"
    assert sorted(rows) == [row + "-", row + r"Błąd\r\n\tat Run()\nend"]


def test_search_has_exception_filters_before_count_and_export_limit(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    events = [
        {"@m": "Worker started"},
        {"@m": "Worker waiting", "@x": ""},
        {"@m": "Other", "@x": "Timeout"},
        {"@m": "Worker stopped", "@x": "Timeout"},
        {"@m": "Retry", "@x": "Worker failed"},
    ]
    (logs / "events.clef").write_text(
        "".join(
            json.dumps({"@t": f"2026-01-01T00:00:0{i}Z", **event}) + "\n"
            for i, event in enumerate(events)
        ),
        encoding="utf-8",
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(logs), str(database)])
    assert ingest.exit_code == 0, ingest.output

    args = ["search", str(database), "Worker", "--has-exception", "--limit", "1"]
    count = runner.invoke(app, [*args, "--count"])
    assert count.exit_code == 0, count.output
    assert count.output == "2\n"

    out = tmp_path / "matches.clef"
    result = runner.invoke(app, [*args, "--out", str(out)])
    assert result.exit_code == 0, result.output
    exported = json.loads(out.read_text(encoding="utf-8"))
    assert exported["@m"] == "Worker stopped"
    assert exported["@x"] == "Timeout"
