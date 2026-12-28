"""How much a stored analysis counts against a storage quota ("stored bytes").

No SQL and no database here: this is the one definition of the number, in plain Python. The SQLite
layer recomputes the same number in SQL (``sqlite_accounting.py``, and frozen inside migration 3),
and a test keeps the two identical.

What is counted, per analysis (all text as UTF-8 bytes):

* the stored result (``result_json``), the Markdown report, the report file name and the source
  name; and
* for every finding, its text columns (rule, title, category, severity, advice, first and last
  seen timestamps); plus
* a fixed **allowance** for each analysis and for each finding, standing in for what a database
  needs besides the text: row and index entries, and the partly filled pages at the end of a
  large value.

What is *not* counted: the size of the uploaded log. ``analyses.size_bytes`` records that, and it
says nothing about what is stored: a 5 MiB upload of 4-byte characters is stored as about 15 MiB,
because JSON escapes each such character as ``\\uXXXX``. The raw upload itself is never stored.

How good the allowance is. Measured with SQLite's default 4 KiB pages, the real overhead of one
analysis ranged from about 0.2 KB (a tiny record) to about 2.6 KB (a record of hundreds of KB, which
is mostly the page rounding of its large values), and about 110 to 150 bytes per finding. The
allowances below (2048 and 128) sit at the upper end of that. They are an approximation by design:
this number is what makes quotas fair between users. It is not the size of the file. The per-user
quota and the global budget are checked against this number (``sqlite_repository.py``,
``_enforce_limits``); the free-disk reserve is checked against the real free space of the disk.
Nothing in this module limits anything by itself.

Changing either allowance changes the stored bytes of every analysis, so the existing rows must be
recounted afterwards (``python -m src.storage recount``).
"""

from typing import Optional, Sequence

from src.storage.base import FindingRow

# Allowance for what a database stores besides the text (see the module docstring).
ANALYSIS_OVERHEAD_BYTES = 2048
FINDING_OVERHEAD_BYTES = 128


def text_bytes(value: Optional[str]) -> int:
    """The number of bytes ``value`` takes as UTF-8 (0 for None)."""
    return len(value.encode("utf-8")) if value else 0


def stored_bytes(
    result_json: str,
    report_markdown: str,
    report_filename: str,
    source_name: str,
    findings: Sequence[FindingRow],
) -> int:
    """Return how many bytes a stored analysis counts against a quota.

    Args:
        result_json: The stored result, exactly as written to the database.
        report_markdown: The stored Markdown report.
        report_filename: The report's download name.
        source_name: The source name kept next to the result.
        findings: The finding rows that are stored with it.

    Raises:
        UnicodeEncodeError: If a value holds a lone surrogate, which no database stores.
    """
    total = (
        ANALYSIS_OVERHEAD_BYTES
        + text_bytes(result_json)
        + text_bytes(report_markdown)
        + text_bytes(report_filename)
        + text_bytes(source_name)
    )
    for finding in findings:
        total += (
            FINDING_OVERHEAD_BYTES
            + text_bytes(finding.rule)
            + text_bytes(finding.title)
            + text_bytes(finding.category)
            + text_bytes(finding.severity)
            + text_bytes(finding.advice)
            + text_bytes(finding.first_seen)
            + text_bytes(finding.last_seen)
        )
    return total
