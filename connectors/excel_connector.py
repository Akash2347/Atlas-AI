from pathlib import Path
import re

import pandas as pd

from config import ACTIVE_SPREADSHEET_EXTENSIONS

_UNNAMED_COL_RE = re.compile(r"^unnamed:\s*\d+$", re.I)
_CTRL_WS_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _normalize_dataframe_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Safely normalize missing, unnamed, control-character, or duplicate spreadsheet headers."""
    if frame is None or len(frame.columns) == 0:
        return frame
    seen: dict[str, int] = {}
    new_cols: list[str] = []
    for idx, raw_col in enumerate(frame.columns):
        if pd.isna(raw_col):
            base = ""
        else:
            base = _CTRL_WS_RE.sub(" ", str(raw_col)).strip()
            base = " ".join(base.split())
        if not base or _UNNAMED_COL_RE.match(base):
            base = f"column_{idx + 1}"
        if len(base) > 128:
            base = base[:128].strip() or f"column_{idx + 1}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        col_name = base if count == 0 else f"{base}_{count + 1}"
        while col_name in seen and count > 0:
            count += 1
            seen[base] = count
            col_name = f"{base}_{count + 1}"
        if col_name != base:
            seen[col_name] = 1
        new_cols.append(col_name)
    if list(frame.columns) != new_cols:
        frame = frame.copy()
        frame.columns = new_cols
    return frame


class ExcelConnector:

    def __init__(self, path):
        self.path = Path(path)

        if not self.path.exists():
            raise FileNotFoundError(f"File not found: {self.path}")

        if self.path.suffix.lower() not in ACTIVE_SPREADSHEET_EXTENSIONS:
            raise ValueError(
                f"Unsupported file type: {self.path.suffix}"
            )

    def get_sheets(self):
        """Return inspected workbook sheets and release the file handle."""
        if self.path.suffix.lower() == ".csv":
            return ["CSV"]
        with pd.ExcelFile(self.path) as workbook:
            return workbook.sheet_names

    def load_sheet(self, sheet=None):
        """Load one sheet as a DataFrame, safely handling empty sheets and unusual headers."""
        if self.path.suffix.lower() == ".csv":
            if sheet not in (None, "CSV"):
                raise ValueError("CSV sources have one sheet named CSV")
            try:
                frame = pd.read_csv(self.path)
            except pd.errors.EmptyDataError:
                frame = pd.DataFrame()
            return _normalize_dataframe_columns(frame)
        if sheet is None:
            sheets = self.get_sheets()

            if not sheets:
                raise ValueError("Excel file contains no sheets.")

            sheet = sheets[0]

        frame = pd.read_excel(
            self.path,
            sheet_name=sheet
        )
        return _normalize_dataframe_columns(frame)

    def load_all(self):
        """Load all sheets and return {source_name: DataFrame}."""
        sources = {}

        for sheet in self.get_sheets():
            source_name = f"{self.path.name}::{sheet}"
            frame = self.load_sheet(sheet)
            frame.attrs["source_path"] = str(self.path.resolve())
            frame.attrs["source_mtime_ns"] = self.path.stat().st_mtime_ns
            frame.attrs["source_size"] = self.path.stat().st_size
            frame.attrs["source_sheet"] = sheet
            sources[source_name] = frame

        return sources
