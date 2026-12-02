"""Show anomalies from a persisted CLEF sample."""

import json

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402


@pytest.mark.parametrize(("last_errors", "last_elapsed"), [(1, 10), (3, 30)])
def test_anomalies_displays_detected_intervals(tmp_path, last_errors, last_elapsed):
    buckets = [(1, 10), (last_errors, last_elapsed)]
    events = [
        {
            "@t": f"2026-01-01T00:{minute:02d}:30Z",
            "@l": "Error" if index < errors else "Information",
            "RequestPath": "/orders",
            "Elapsed": elapsed,
        }
        for minute, (errors, elapsed) in enumerate(buckets)
        for index in range(5)
    ]
    (tmp_path / "http.clef").write_text(
        "".join(f"{json.dumps(event)}\n" for event in events), encoding="utf-8"
    )
    database = tmp_path / "events.duckdb"
    runner = CliRunner()
    ingest = runner.invoke(app, ["ingest", str(tmp_path), str(database)])
    assert ingest.exit_code == 0, ingest.output

    result = runner.invoke(app, ["anomalies", str(database)])

    assert result.exit_code == 0, result.output
    if last_errors == 1:
        assert result.output == "No anomalies.\n"
    else:
        interval = "2026-01-01T00:01:00+00:00\t2026-01-01T00:02:00+00:00"
        assert result.output == (
            "Error count spikes\nStart (UTC)\tEnd (UTC)\tErrors\tBaseline\n"
            f"{interval}\t3\t1.00\n"
            "\nResponse time spikes\n"
            "Start (UTC)\tEnd (UTC)\tEndpoint\tp95 (ms)\tBaseline (ms)\n"
            f"{interval}\t/orders\t30.00\t10.00\n"
        )
