"""Discovery of supported log files in a directory."""

import pytest

from loglens.discovery import find_log_files


@pytest.mark.parametrize("use_string", [False, True])
def test_find_log_files_filters_and_sorts(tmp_path, use_string):
    for name in (
        "z.clef", "a.json", "b.CLEF", "c.JSON", "logs.CLEF.GZ", "archive.gz",
        "notes.txt", "x.json.bak", "noext",
    ):
        (tmp_path / name).write_text("", encoding="utf-8")
    nested = tmp_path / "nested.clef"
    nested.mkdir()
    (nested / "hidden.json").write_text("", encoding="utf-8")

    files = find_log_files(str(tmp_path) if use_string else tmp_path)

    expected = ("a.json", "b.CLEF", "c.JSON", "logs.CLEF.GZ", "z.clef")
    assert files == [tmp_path / name for name in expected]


def test_find_log_files_empty_directory(tmp_path):
    assert find_log_files(tmp_path) == []


@pytest.mark.parametrize("recursive", [False, True])
def test_find_log_files_missing_directory(tmp_path, recursive):
    with pytest.raises(FileNotFoundError):
        find_log_files(tmp_path / "missing", recursive=recursive)


@pytest.mark.parametrize("recursive", [False, True])
def test_find_log_files_rejects_file_input(tmp_path, recursive):
    path = tmp_path / "events.clef"
    path.write_text("", encoding="utf-8")

    with pytest.raises(NotADirectoryError):
        find_log_files(path, recursive=recursive)


def test_find_log_files_recursive_sorts_relative_paths(tmp_path):
    expected = ["a/deep/events.CLEF.GZ", "a/events.json", "b/events.json", "root.clef"]
    for name in [*reversed(expected), "a/deep/ignored.txt"]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / "a" / "cycle").symlink_to(tmp_path, target_is_directory=True)

    files = find_log_files(tmp_path, recursive=True)

    assert files == [tmp_path / name for name in expected]
