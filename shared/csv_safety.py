"""Keep exported CSV cells from running as spreadsheet formulas (CWE-1236, "CSV injection").

A cell that begins with ``=``, ``+``, ``-`` or ``@`` (or a tab or line break) runs as a formula when the file is opened
in Excel. Customer names, company names and notes are typed by people, so every text cell goes through
:func:`csv_safe`. Shared by the Excel service's exports (``services/excel/_tables.py``) and the platform console's
tenant-list export.
"""

from typing import Any

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
LEADING_FORMULA_CHARS = ("=", "+", "-", "@")


def csv_safe(value: Any) -> Any:
    """`value` as it may be written to a csv cell.

    Text that a spreadsheet would read as a formula gets a leading apostrophe. Numbers, dates and None are returned as
    they are, so a negative amount held as a number is not mistaken for a formula.
    """
    if isinstance(value, str) and (
        value.startswith(FORMULA_PREFIXES) or value.lstrip(" \t\r\n").startswith(LEADING_FORMULA_CHARS)
    ):
        return f"'{value}"
    return value
