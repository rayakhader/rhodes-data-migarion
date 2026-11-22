"""Read the Combined Loans Applications workbook.

Loan sheets ('S Loan App', 'C Loan App'): rows 1-5 are statistics / lookup names,
row 6 holds the column names, data start at row 7. Columns are read BY NAME because
the column order differs between the S and C sheets (columns 231-247).
Code sheets ('S Branch Code', ...): row 1 holds the column names.
"""
import datetime as dt
import logging
import os
import pickle

from openpyxl import load_workbook

log = logging.getLogger(__name__)

LOAN_SHEET = "{sys} Loan App"
LOAN_HEADER_ROW = 6


def norm_code(value):
    """Normalise a code: 10, '010', 10.0 -> '10'; text is trimmed. Empty -> None."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if text == "":
        return None
    try:
        return str(int(text))
    except ValueError:
        try:
            f = float(text)
            return str(int(f)) if f.is_integer() else text
        except ValueError:
            return text


def to_number(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip().replace(",", "")
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def to_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day)
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def to_text(value, max_len=None):
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    return text[:max_len] if max_len else text


class SourceWorkbook:
    """Loads every sheet once; optional pickle cache makes re-runs fast."""

    def __init__(self, path, cache_dir=None):
        self.path = path
        self.sheets = {}
        cache = None
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
            stamp = int(os.path.getmtime(path))
            cache = os.path.join(cache_dir, f"source_{stamp}.pkl")
            if os.path.exists(cache):
                log.info("Loading source from cache %s", cache)
                with open(cache, "rb") as fh:
                    self.sheets = pickle.load(fh)
                return
        log.info("Reading workbook %s (this takes a minute)", path)
        wb = load_workbook(path, read_only=True, data_only=True)
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            if ws.title.endswith("Loan App"):
                for _ in range(LOAN_HEADER_ROW - 1):
                    next(rows, None)
            header = next(rows, None)
            if not header:
                self.sheets[ws.title] = []
                continue
            names = [str(h).strip() if h is not None else None for h in header]
            data = []
            for r in rows:
                if r is None or all(v is None or (isinstance(v, str) and v.strip() == "") for v in r):
                    continue
                data.append({n: r[i] if i < len(r) else None for i, n in enumerate(names) if n})
            self.sheets[ws.title] = data
            log.debug("Sheet %s: %d rows", ws.title, len(data))
        wb.close()
        if cache:
            with open(cache, "wb") as fh:
                pickle.dump(self.sheets, fh)

    def sheet(self, system, name):
        title = f"{system} {name}"
        if title not in self.sheets:
            log.warning("Sheet '%s' not found", title)
            return []
        return self.sheets[title]

    def loans(self, system):
        return self.sheet(system, "Loan App")
