"""Find supported log files before reading their events."""

from pathlib import Path


def find_log_files(directory: str | Path) -> list[Path]:
    """Return immediate log files sorted by case-sensitive filename.

    Match .clef, .json and .clef.gz extensions case-insensitively.
    Subdirectories are excluded. Missing or non-directory inputs propagate
    filesystem errors.
    """
    return sorted(
        (
            path
            for path in Path(directory).iterdir()
            if (
                path.suffix.lower() in {".clef", ".json"}
                or path.name.lower().endswith(".clef.gz")
            )
            and path.is_file()
        ),
        key=lambda path: path.name,
    )
