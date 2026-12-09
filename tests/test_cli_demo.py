"""The demo analyzes the bundled .NET sample from any working directory."""

from importlib.resources import files
from pathlib import Path

import pytest


@pytest.fixture
def invoke_demo():
    pytest.importorskip("duckdb")
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from loglens.cli import app

    def invoke(*args):
        return CliRunner().invoke(app, ["demo", *args])

    return invoke


def test_demo_writes_report_outside_repository(tmp_path, monkeypatch, invoke_demo):
    monkeypatch.chdir(tmp_path)

    result = invoke_demo("--out", "demo.md")

    assert result.exit_code == 0, result.output
    markdown = (tmp_path / "demo.md").read_text(encoding="utf-8")
    assert markdown.startswith("# LogLens report\n")
    assert "Total events: 1\n" in markdown
    assert "| Error | 1 |" in markdown
    assert "| /api/orders | 1 | 100.00% | 62.80 | 62.80 | 62.80 |" in markdown


def test_demo_prints_markdown(invoke_demo):
    result = invoke_demo()

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("# LogLens report\n")
    assert "Total events: 1\n" in result.stdout


def test_bundled_sample_matches_shared_dotnet_fixture():
    shared_sample = Path(__file__).resolve().parents[1] / "samples/dotnet-error.clef"
    bundled_sample = files("loglens").joinpath("samples", "dotnet-error.clef")

    assert bundled_sample.read_bytes() == shared_sample.read_bytes()
