"""Search ingested CLEF messages through the CLI."""

import json

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402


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
