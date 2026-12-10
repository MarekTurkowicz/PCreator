"""The report command analyzes a directory and selects an output format."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("typer")

from rich.text import Text  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402


def test_report_writes_markdown_from_samples(tmp_path):
    samples = Path(__file__).parents[1] / "samples"
    output = tmp_path / "report.md"
    output.write_text("previous report", encoding="utf-8")

    result = CliRunner().invoke(app, ["report", str(samples), "--out", str(output)])

    assert result.exit_code == 0, result.output
    markdown = output.read_text(encoding="utf-8")
    assert markdown.startswith("# LogLens report\n")
    assert "| Warning | 1 |" in markdown
    assert "## Endpoints\n" in markdown
    assert list(tmp_path.iterdir()) == [output]


def test_report_preserves_existing_file_when_replacement_fails(tmp_path, monkeypatch):
    samples = Path(__file__).parents[1] / "samples"
    output = tmp_path / "report.md"
    previous_report = b"previous report\r\n"
    output.write_bytes(previous_report)

    def fail_replace(temporary, destination):
        assert destination == output
        assert temporary.parent == output.parent
        assert temporary.read_text(encoding="utf-8").startswith("# LogLens report\n")
        assert output.read_bytes() == previous_report
        raise OSError("simulated replacement failure")

    monkeypatch.setattr(Path, "replace", fail_replace)

    result = CliRunner().invoke(app, ["report", str(samples), "--out", str(output)])

    assert result.exit_code == 1, result.output
    assert "simulated replacement failure" in result.stderr
    assert output.read_bytes() == previous_report
    assert list(tmp_path.iterdir()) == [output]


def test_report_filters_by_since_and_prints_markdown(tmp_path):
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(minutes=5)).isoformat()
    old = (now - timedelta(days=1)).isoformat()
    (tmp_path / "requests.clef").write_text(
        f'{{"@t":"{old}","@l":"Error","RequestPath":"/old"}}\n'
        f'{{"@t":"{recent}","RequestPath":"/recent"}}\n',
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["report", str(tmp_path), "--since", "2h"])

    assert result.exit_code == 0, result.output
    assert "Total events: 1\n" in result.stdout
    assert "| /recent | 1 |" in result.stdout
    assert "/old" not in result.stdout


def test_report_rejects_invalid_since_before_writing_output(tmp_path):
    output = tmp_path / "report.md"
    result = CliRunner().invoke(
        app, ["report", str(tmp_path), "--since", "yesterday", "--out", str(output)]
    )

    assert result.exit_code != 0
    assert "since must be a positive integer" in result.output
    assert not output.exists()


@pytest.mark.parametrize(
    ("extension", "prefix"),
    [
        (".HTML", "<!doctype html>\n"),
        (".htm", "<!doctype html>\n"),
        (".csv", "endpoint,request_count,error_rate,p50_ms,p95_ms,p99_ms\r\n"),
        (".markdown", "# LogLens report\n"),
        ("", "# LogLens report\n"),
    ],
)
def test_report_infers_format_from_output_extension(tmp_path, extension, prefix):
    output = tmp_path / f"report{extension}"

    result = CliRunner().invoke(app, ["report", str(tmp_path), "--out", str(output)])

    assert result.exit_code == 0, result.output
    assert output.read_bytes().startswith(prefix.encode())
    assert result.stdout == ""


def test_report_accepts_explicit_format_on_stdout(tmp_path):
    result = CliRunner().invoke(app, ["report", str(tmp_path), "--format", "html"])

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("<!doctype html>\n")


@pytest.mark.parametrize("options", [[], ["--format", "JSON"]])
def test_report_selects_json(tmp_path, options):
    logs = tmp_path / "logs"
    logs.mkdir()
    output = tmp_path / ("report.JSON" if not options else "report.md")
    result = CliRunner().invoke(
        app, ["report", str(logs), "--out", str(output), *options]
    )

    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    exported = json.loads(output.read_text(encoding="utf-8"))
    assert exported["total_events"] == 0
    assert exported["endpoints"] == []


def test_report_json_on_stdout_preserves_missing_metrics(tmp_path):
    source = tmp_path / "requests.clef"
    source.write_text('{"RequestPath": "/api"}\n', encoding="utf-8")

    result = CliRunner().invoke(app, ["report", str(tmp_path), "--format", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["endpoints"] == [
        {
            "path": "/api",
            "request_count": 1,
            "error_rate": 0.0,
            "p50_ms": None,
            "p95_ms": None,
            "p99_ms": None,
        }
    ]


def test_report_json_can_replace_output_in_the_input_directory(tmp_path, caplog):
    source = tmp_path / "requests.json"
    source.write_text('{"RequestPath": "/api"}\n', encoding="utf-8")
    output = tmp_path / "report.json"
    runner = CliRunner()
    args = ["report", str(tmp_path), "--out", str(output)]

    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    original = output.read_bytes()
    caplog.clear()

    second = runner.invoke(app, args)
    assert second.exit_code == 0, second.output
    assert not caplog.records
    assert output.read_bytes() == original
    assert json.loads(original)["total_events"] == 1


@pytest.mark.parametrize(
    ("output_format", "endpoint_row"),
    [
        ("markdown", "| REDACTED | 10 | 0.00% | REDACTED | REDACTED | REDACTED |"),
        ("html", "<td>REDACTED</td><td>10</td><td>0.00%</td><td>REDACTED</td>"),
        ("csv", "REDACTED,10,0.0,REDACTED,REDACTED,REDACTED"),
    ],
)
def test_report_masks_properties_in_exports(tmp_path, output_format, endpoint_row):
    measurements = [("2026-01-01T12:00:00Z", 123.45), ("2026-01-01T12:01:00Z", 456.78)]
    events = [
        {"@t": time, "RequestPath": "/private-token", "Elapsed": elapsed}
        for time, elapsed in measurements
        for _ in range(5)
    ]
    events.append({"RequestPath": "/other-private-token", "Elapsed": 123.45})
    source = tmp_path / "requests.clef"
    original = "\n".join(map(json.dumps, events)) + "\n"
    source.write_text(original, encoding="utf-8")

    result = CliRunner().invoke(
        app,
        [
            "report", str(tmp_path), "--format", output_format,
            "--mask-property", "RequestPath", "--mask-property", "Elapsed",
        ],
    )

    assert result.exit_code == 0, result.output
    assert endpoint_row in result.stdout
    assert "private-token" not in result.stdout
    assert "123.45" not in result.stdout
    assert "456.78" not in result.stdout
    if output_format != "csv":
        assert "Response time spikes" in result.stdout
    assert source.read_text(encoding="utf-8") == original


def test_report_explicit_format_overrides_output_extension(tmp_path):
    output = tmp_path / "report.md"
    result = CliRunner().invoke(
        app, ["report", str(tmp_path), "--format", "csv", "--out", str(output)]
    )

    assert result.exit_code == 0, result.output
    assert output.read_text(encoding="utf-8").startswith("endpoint,request_count,")


@pytest.mark.parametrize(
    ("options", "message"),
    [(["--format", "xml"], "--format"), ([], "Unsupported report extension")],
)
def test_report_rejects_unsupported_formats(tmp_path, options, message):
    output = tmp_path / "report.xml"
    output.write_text("existing report", encoding="utf-8")

    result = CliRunner().invoke(
        app, ["report", str(tmp_path), "--out", str(output), *options]
    )

    assert result.exit_code == 2, result.output
    error_output = Text.from_ansi(result.output).plain
    assert message in error_output
    assert "xml" in error_output
    assert output.read_text(encoding="utf-8") == "existing report"
