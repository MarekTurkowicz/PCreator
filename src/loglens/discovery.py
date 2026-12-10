"""Find supported log files before reading their events."""

from pathlib import Path


def _raise_walk_error(error: OSError) -> None:
    raise error


def find_log_files(directory: str | Path, *, recursive: bool = False) -> list[Path]:
    """Return log files sorted by case-sensitive relative path.

    Match .clef, .json and .clef.gz extensions case-insensitively.
    Search subdirectories only when recursive is true, without following directory
    symlinks. Filesystem errors propagate.
    """
    root = Path(directory)
    if recursive:
        candidates = (
            parent / filename
            for parent, _, filenames in root.walk(on_error=_raise_walk_error)
            for filename in filenames
        )
    else:
        candidates = root.iterdir()

    return sorted(
        (
            path
            for path in candidates
            if (
                path.suffix.lower() in {".clef", ".json"}
                or path.name.lower().endswith(".clef.gz")
            )
            and path.is_file()
        ),
        key=lambda path: path.relative_to(root).as_posix(),
    )
