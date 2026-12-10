"""Read a log file from disk and turn it into parsed log entries.

This module sits between the file system and :mod:`src.parser`::

    path on disk --> lines of text --> LogEntry objects

Everything that can go wrong while touching the file system (missing file,
no permission, a folder instead of a file, ...) is converted into one
exception type, :class:`LogReadError`, with a message a human can act on.
Callers such as the command-line interface then only need to catch that one
exception.
"""

from pathlib import Path
from typing import List, Union

from src.parser import LogEntry, parse_lines


class LogReadError(Exception):
    """Raised when a log file cannot be read.

    The original low-level error is available as ``__cause__``.
    """


def read_log_file(path: Union[str, Path]) -> List[LogEntry]:
    """Read a log file and return its parsed entries.

    Undecodable bytes (corrupted data in a kernel log, for example) are
    replaced with the Unicode replacement character instead of aborting the
    whole analysis. Blank lines are skipped. An empty file gives an empty
    list, not an error.

    Args:
        path: Location of the log file, as a string or :class:`~pathlib.Path`.

    Returns:
        All entries in the file, in file order.

    Raises:
        LogReadError: If the file is missing, is a directory, cannot be read
            because of permissions, or cannot be opened for any other
            operating-system reason.
    """
    try:
        log_path = Path(path)
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            # list() reads the whole file *inside* the ``with`` block, so any
            # error is raised here, while we can still translate it.
            return list(parse_lines(handle))
    except FileNotFoundError as exc:
        raise LogReadError(f"Log file not found: {path}") from exc
    except IsADirectoryError as exc:
        raise LogReadError(f"Expected a file but got a directory: {path}") from exc
    except PermissionError as exc:
        raise LogReadError(
            f"Permission denied reading {path} (try sudo, or check the file mode)"
        ) from exc
    except (OSError, ValueError, TypeError) as exc:
        # OSError: any other file-system problem (e.g. "not a directory").
        # ValueError: invalid path text, such as an embedded null byte.
        # TypeError: path is not str or PathLike (for example None).
        raise LogReadError(f"Cannot read {path}: {exc}") from exc
