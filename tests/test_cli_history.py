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
    path.write_bytes(b'{}\ninvalid\n{}\n')
    digest = sha256(path.read_bytes()).hexdigest()
    empty = tmp_path / "empty.clef"
    empty.touch()
    run_cli("ingest", tmp_path, database)
    run_cli("ingest", tmp_path, database)
    path.write_bytes(b'{}\n')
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
    old.write_bytes(b'{}\n')
    digest = sha256(old.read_bytes()).hexdigest()
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE ingested_files (sha256 VARCHAR PRIMARY KEY)")
        connection.execute("INSERT INTO ingested_files VALUES (?)", [digest])

    legacy = f"-\t{digest}\t-\t-"
    assert run_cli("history", database).splitlines()[1:] == [legacy]
    assert "No data." in run_cli("history", database, "--source", old)
    new = tmp_path / "new.clef"
    new.write_bytes(b'{"@m":"new"}\n')
    assert "Inserted events: 1" in run_cli("ingest", tmp_path, database)
    rows = run_cli("history", database).splitlines()
    assert len(rows) == 3
    assert rows[1] == legacy
    assert rows[2].endswith(f"\t1\t{new}")


def test_history_without_file_registry(tmp_path):
    database = tmp_path / "empty.db"
    with duckdb.connect(str(database)):
        pass
    assert "No data." in run_cli("history", database)
