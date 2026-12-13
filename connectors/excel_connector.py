from pathlib import Path

import pandas as pd

from config import ACTIVE_SPREADSHEET_EXTENSIONS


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
        """Load one sheet as a DataFrame."""
        if self.path.suffix.lower() == ".csv":
            if sheet not in (None, "CSV"):
                raise ValueError("CSV sources have one sheet named CSV")
            return pd.read_csv(self.path)
        if sheet is None:
            sheets = self.get_sheets()

            if not sheets:
                raise ValueError("Excel file contains no sheets.")

            sheet = sheets[0]

        return pd.read_excel(
            self.path,
            sheet_name=sheet
        )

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
