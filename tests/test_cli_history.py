import csv
from hashlib import sha256

import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("typer")

from typer.testing import CliRunner  # noqa: E402

from loglens.cli import app  # noqa: E402

runner = CliRunner()


def run_cli(command, *paths):
    result = runner.invoke(app, [command, *map(str, paths)])
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("filter_source", [False, True])
def test_history_counts_each_import_once(tmp_path, filter_source):
    database = tmp_path / "logs.db"
    path = tmp_path / "app.clef"
    path.write_bytes(b"{}\ninvalid\n{}\n")
    digest = sha256(path.read_bytes()).hexdigest()
    empty = tmp_path / "empty.clef"
    empty.touch()
    run_cli("ingest", tmp_path, database)
    run_cli("ingest", tmp_path, database)
    path.write_bytes(b"{}\n")
    run_cli("ingest", tmp_path, database)

    path.unlink()
    options = ["--source", path] if filter_source else []
    rows = run_cli("history", database, *options).splitlines()
    assert rows[0] == "Imported (UTC)\tSHA-256\tEvents\tFile"
    assert rows[1].endswith(f"\t{digest}\t2\t{path}")
    assert rows[-1].endswith(f"\t1\t{path}")
    if filter_source:
        assert len(rows) == 3
        assert "No data." in run_cli("history", database, "--source", path.name)
    else:
        assert len(rows) == 4
        assert rows[2].endswith(f"\t0\t{empty}")


def test_history_before_and_after_legacy_ingest(tmp_path):
    database = tmp_path / "logs.db"
    old = tmp_path / "old.clef"
    old.write_bytes(b"{}\n")
    digest = sha256(old.read_bytes()).hexdigest()
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE ingested_files (sha256 VARCHAR PRIMARY KEY)")
        connection.execute("INSERT INTO ingested_files VALUES (?)", [digest])

    legacy = f"-\t{digest}\t-\t-"
    assert run_cli("history", database).splitlines()[1:] == [legacy]
    assert "No data." in run_cli("history", database, "--source", old)
    assert "No data." in run_cli("history", database, "--end", "2100-01-01")
    new = tmp_path / "new.clef"
    new.write_bytes(b'{"@m":"new"}\n')
    assert "Inserted events: 1" in run_cli("ingest", tmp_path, database)
    rows = run_cli("history", database).splitlines()
    assert len(rows) == 3
    assert rows[1] == legacy
    assert rows[2].endswith(f"\t1\t{new}")
    stamp = rows[2].split("\t")[0]
    for option in ("--start", "--end"):
        assert run_cli("history", database, option, stamp).splitlines() == [
            rows[0],
            rows[2],
        ]


def test_history_without_file_registry(tmp_path):
    database = tmp_path / "empty.db"
    with duckdb.connect(str(database)):
        pass
    assert "No data." in run_cli("history", database)


def test_history_import_time_bounds_and_source(tmp_path):
    database = tmp_path / "logs.db"
    with duckdb.connect(str(database)) as connection:
        connection.execute("""
            CREATE TABLE ingested_files (
                sha256 VARCHAR, imported_at TIMESTAMPTZ, event_count INTEGER,
                file_path VARCHAR
            )
        """)
        connection.executemany(
            "INSERT INTO ingested_files VALUES (?, ?, 1, ?)",
            [
                ("before", "2025-01-01 09:59:59+00", "app"),
                ("first", "2025-01-01 10:00:00+00", "app"),
                ("other", "2025-01-01 10:30:00+00", "other"),
                ("last", "2025-01-01 11:00:00+00", "app"),
                ("after", "2025-01-01 11:00:01+00", "app"),
            ],
        )
    start = "2025-01-01T12:00:00+02:00"
    end = "2025-01-01T11:00:00Z"
    output = run_cli(
        "history", database, "--start", start, "--end", end, "--source", "app"
    )
    assert [row.split("\t")[1] for row in output.splitlines()[1:]] == ["first", "last"]

    result = runner.invoke(
        app, ["history", str(database), "--start", end, "--end", start]
    )
    assert result.exit_code == 2
    assert "start must be before or equal to end" in result.output


def test_history_csv_quotes_paths_and_keeps_header_for_empty_results(tmp_path):
    database = tmp_path / "logs.db"
    out = tmp_path / "history.csv"
    source = 'logi/żądania, "api".clef'
    with duckdb.connect(str(database)) as connection:
        connection.execute("""
            CREATE TABLE ingested_files (
                sha256 VARCHAR, imported_at TIMESTAMPTZ, event_count INTEGER,
                file_path VARCHAR
            )
        """)
        connection.execute(
            "INSERT INTO ingested_files VALUES ('abc', '2025-01-01 12:00:00+02', 0, ?)",
            [source],
        )

    header = ["imported_at", "sha256", "event_count", "file_path"]
    assert run_cli("history", database, "--out", out) == ""
    with out.open(encoding="utf-8", newline="") as stream:
        assert list(csv.reader(stream)) == [
            header,
            ["2025-01-01T10:00:00+00:00", "abc", "0", source],
        ]

    run_cli("history", database, "--source", "missing", "--out", out)
    assert out.read_text(encoding="utf-8").splitlines() == [",".join(header)]


def test_history_csv_protects_database(tmp_path):
    database = tmp_path / "logs.db"
    with duckdb.connect(str(database)):
        pass
    result = runner.invoke(app, ["history", str(database), "--out", str(database)])
    assert result.exit_code == 2
    assert "Cannot overwrite the database" in result.output
    assert "No data." in run_cli("history", database)
