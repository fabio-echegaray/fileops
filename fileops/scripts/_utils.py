from pathlib import Path
from typing import Tuple, List, Optional

import pandas as pd
from openpyxl import load_workbook

from fileops.scripts._schema import detect_summary_schema


def read_summary_list(path: Path) -> Tuple[pd.DataFrame, pd.DataFrame | None]:
    """
    Read a summary spreadsheet (xlsx only) into a pandas DataFrame together
    with its Channels sheet when present.

    The current schema is enforced: legacy or non-xlsx inputs raise
    LegacyFormatError instead of being silently misread.
    """
    detect_summary_schema(path)
    df = pd.read_excel(path, sheet_name="Files-Timeseries").fillna('')
    try:
        ch = pd.read_excel(path, sheet_name="Channels").fillna('')
    except (KeyError, ValueError):
        ch = None
    return df, ch


SETTINGS_SHEET = "Settings"
BASE_PATH_KEY = "base_path"


def write_summary_base(book, base: Optional[Path]):
    """Record the base path that the summary's relative paths refer to, in a Settings sheet.

    *book* is an openpyxl workbook. Nothing is written when *base* is None.
    """
    if base is None:
        return
    if SETTINGS_SHEET in book.sheetnames:
        del book[SETTINGS_SHEET]
    ws = book.create_sheet(SETTINGS_SHEET)
    ws.append(["key", "value"])
    ws.append([BASE_PATH_KEY, Path(base).absolute().as_posix()])


def read_summary_base(path: Path) -> Optional[Path]:
    """Return the base path stored in a summary workbook, or None if it has none."""
    book = load_workbook(path, read_only=True)
    try:
        if SETTINGS_SHEET not in book.sheetnames:
            return None
        for row in book[SETTINGS_SHEET].iter_rows(min_row=2, values_only=True):
            if row and row[0] == BASE_PATH_KEY and row[1]:
                return Path(str(row[1]))
        return None
    finally:
        book.close()


def _path_relative(path, relative_path) -> Path:
    try:
        path = Path(path)
        rel_path = path.relative_to(relative_path)
        return rel_path
    except ValueError:  # when relative_path is not in the subpath of path
        return path


def path_relative(df: pd.DataFrame, to: Path, path_columns=List[str]) -> pd.DataFrame:
    for c in path_columns:
        # replace the column (not df.loc[:, c] = ...) so that pandas does not try
        # to cast the Path objects back into the column's existing dtype (e.g. the
        # strict 'str' dtype under pandas 3.x), which raises
        # "TypeError: Invalid value '...' for dtype 'str'".
        df[c] = df[c].apply(_path_relative, args=(to,))

    return df