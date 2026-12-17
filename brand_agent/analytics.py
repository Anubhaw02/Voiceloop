"""Read daily LinkedIn export totals only. Never save a workbook or contact data."""
from __future__ import annotations

import csv
from datetime import date, datetime
from io import BytesIO, StringIO
from zipfile import ZipFile


def _sheet(data):
    from openpyxl import load_workbook

    with ZipFile(BytesIO(data)) as archive:
        if len(archive.filelist) > 150 or sum(f.file_size for f in archive.filelist) > 10_000_000:
            raise ValueError("Large workbook")
    book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        sheet = next((s for s in book if s.title.strip().casefold() == "engagement"), book.active)
        yield from sheet.iter_rows(max_row=1502, max_col=20, values_only=True)
    finally:
        book.close()


def _day(value):
    if isinstance(value, date):
        return value.isoformat()[:10]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%b %d, %Y"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError("Invalid date")


def _count(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    value = str(value).strip().replace(",", "")
    if not value.isdecimal() or len(value) > 12:
        raise ValueError("Expected a positive count or zero")
    return int(value)


def summarize(data, filename):
    if len(data) > 2_000_000:
        raise ValueError("Too large")
    if filename.lower().endswith(".xlsx"):
        rows = _sheet(data)
    elif filename.lower().endswith(".csv"):
        rows = csv.reader(StringIO(data.decode("utf-8-sig")))
    else:
        raise ValueError("Unexpected extension")
    indices = None
    days = {}
    for number, row in enumerate(rows):
        if number > 1500:
            raise ValueError("Too many rows")
        if not indices:
            columns = [str(c).strip().casefold() for c in row]
            expected = ["date", "impressions", "engagements"]
            if all(k in columns for k in expected):
                indices = [columns.index(k) for k in expected]
            continue
        if not any(v is not None and str(v).strip() for v in row):
            continue
        when, views, actions = (row[i] for i in indices)
        day = _day(when)
        if day in days:
            raise ValueError("Duplicate day")
        days[day] = (_count(views), _count(actions))
    if not days:
        raise ValueError("No engagement rows")
    views, actions = (sum(col) for col in zip(*days.values()))
    return {"first": min(days), "last": max(days), "days": len(days),
            "impressions": views, "engagements": actions,
            "rate": round(100 * actions / views, 2) if views else None}
