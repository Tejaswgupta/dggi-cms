"""
Generate the Excel templates handed to new-workspace users.

Output (default: <repo>/templates/registers/):
  00_ALL_REGISTERS.xlsx      one workbook, one sheet per register
  01_..._Register.xlsx ...   one workbook per register (same sheet layout)

Each data sheet has: header row 1 (required columns end in *, hover for help),
dropdowns for every pick-list, date / number validation, data from row 2.
A "Field Guide" sheet lists every column with format, allowed values and an example.

Usage:
    python3 scripts/register_templates/generate_templates.py [output_dir]
"""

import os
import sys

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

sys.path.insert(0, os.path.dirname(__file__))
import spec  # noqa: E402

MAX_ROWS = 2000  # rows with validation applied

NAVY = "1F3A5F"
REQ_FILL = PatternFill("solid", fgColor="B7410E")     # required headers
OPT_FILL = PatternFill("solid", fgColor=NAVY)
HEAD_FONT = Font(bold=True, color="FFFFFF", name="Calibri", size=11)
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
DATE_FMT = "DD-MM-YYYY"

TYPE_FORMAT = {
    "text": "Text",
    "date": "Date, DD-MM-YYYY",
    "lakh": "Number in Rs. LAKHS (e.g. 125.5)",
    "select": "Pick from dropdown",
    "group": "Pick from dropdown",
    "sio": "Officer name or e-mail",
    "case": "Case number (text)",
    "arrest": "Arrest Register ID",
}


def _lists_sheet(wb, registers):
    """Hidden sheet holding every dropdown list; returns {(sheet, field): range_ref}."""
    ws = wb.create_sheet("Lists")
    refs, col = {}, 1
    seen = {}
    for r in registers:
        for c in r.cols:
            if not c.options:
                continue
            key = tuple(c.options)
            if key not in seen:
                letter = get_column_letter(col)
                for i, v in enumerate(c.options, start=1):
                    ws.cell(row=i, column=col, value=v)
                seen[key] = f"Lists!${letter}$1:${letter}${len(c.options)}"
                col += 1
            refs[(r.sheet, c.field)] = seen[key]
    ws.sheet_state = "hidden"
    return refs


def _data_sheet(wb, r, refs, first=False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = r.sheet
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 42
    for i, c in enumerate(r.cols, start=1):
        cell = ws.cell(row=1, column=i, value=spec.header_text(c))
        cell.font = HEAD_FONT
        cell.fill = REQ_FILL if c.required else OPT_FILL
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        cell.border = BORDER
        tip = [("REQUIRED. " if c.required else "Optional. ") + TYPE_FORMAT.get(c.type, "")]
        if c.field == "record_id":
            tip = [r.id_help]
        elif c.help:
            tip.append(c.help)
        cm = Comment("\n".join(tip), "DGGI")
        cm.width, cm.height = 280, 110
        cell.comment = cm
        ws.column_dimensions[get_column_letter(i)].width = max(c.width, 12)
        letter = get_column_letter(i)
        rng = f"{letter}2:{letter}{MAX_ROWS}"
        # type-specific formatting + validation
        if c.type == "date":
            for row in range(2, MAX_ROWS + 1):
                ws.cell(row=row, column=i).number_format = DATE_FMT
            dv = DataValidation(type="date", operator="greaterThan", formula1="36526",  # > 01-01-2000
                                allow_blank=True, showErrorMessage=True, errorTitle="Date",
                                error="Enter a date as DD-MM-YYYY, e.g. 14-08-2026")
            dv.add(rng); ws.add_data_validation(dv)
        elif c.type == "lakh":
            for row in range(2, MAX_ROWS + 1):
                ws.cell(row=row, column=i).number_format = "0.00"
            dv = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0",
                                allow_blank=True, showErrorMessage=True, errorTitle="Amount",
                                error="Enter the amount in LAKHS as a plain number, e.g. 125.5")
            dv.add(rng); ws.add_data_validation(dv)
        elif c.options:
            dv = DataValidation(type="list", formula1=f"={refs[(r.sheet, c.field)]}",
                                allow_blank=True, showErrorMessage=True, errorTitle="Pick from the list",
                                error="Please choose one of the values in the dropdown.")
            dv.add(rng); ws.add_data_validation(dv)
        elif c.type == "text":
            for row in range(2, MAX_ROWS + 1):
                ws.cell(row=row, column=i).number_format = "@"  # keep GSTINs / IDs as text
    ws.sheet_view.zoomScale = 90
    return ws


def _guide_sheet(wb, registers, title):
    ws = wb.create_sheet("Field Guide", 0)
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14, color=NAVY)
    lines = [
        "How to fill",
        "1.  Go to the register's sheet (tabs at the bottom). Row 1 is the header - do not edit, move or delete it.",
        "2.  Enter ONE record per row, starting at row 2. Leave a cell empty if you do not have the information.",
        "3.  Columns marked * (dark orange header) are required. Hover over any header for help.",
        "4.  Dates: DD-MM-YYYY.  Amounts: in Rs. LAKHS as a plain number (125.5 = Rs. 1,25,50,000).  Do not type 'Rs' or commas.",
        "5.  Dropdown columns accept only the listed values. SIO: the officer's full name (or e-mail) as registered in the system.",
        "6.  'Existing Register No.' columns: leave BLANK for new entries (numbers are generated automatically). "
        "Fill only to keep an old official number.",
        "7.  Do not rename sheets or columns, merge cells, or add columns. Extra columns are ignored.",
        "8.  Cases first: a 'Linked Case No.' must match an IR / Non-IR number in the IR / Non-IR Register.",
        "9.  Save as .xlsx and send the file back. Blank rows are ignored.",
    ]
    for i, t in enumerate(lines, start=3):
        ws.cell(row=i, column=1, value=t)
        if i == 3:
            ws.cell(row=i, column=1).font = Font(bold=True)
    row = len(lines) + 5
    heads = ["Register / Sheet", "Column", "Required?", "Format", "Allowed values / notes", "Example"]
    for j, h in enumerate(heads, start=1):
        c = ws.cell(row=row, column=j, value=h)
        c.font, c.fill, c.border = HEAD_FONT, OPT_FILL, BORDER
    row += 1
    for r in registers:
        if r.about:
            ws.cell(row=row, column=1, value=r.sheet).font = Font(bold=True)
            ws.cell(row=row, column=5, value=r.about).font = Font(italic=True)
            row += 1
        for c in r.cols:
            if c.field == "record_id":
                notes = r.id_help
            elif c.options and len(c.options) <= 12:
                notes = " | ".join(c.options) + (f".  {c.help}" if c.help and c.type == "select" and "IR:" in c.help else "")
            elif c.options:
                notes = f"Pick from dropdown ({len(c.options)} values)"
            else:
                notes = c.help
            vals = [r.sheet, c.header, "Yes" if c.required else "", TYPE_FORMAT.get(c.type, ""), notes, c.example]
            for j, v in enumerate(vals, start=1):
                cell = ws.cell(row=row, column=j, value=v)
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                cell.border = BORDER
                if j == 3 and v:
                    cell.font = Font(bold=True, color="B7410E")
            row += 1
    for j, w in enumerate([26, 34, 10, 30, 70, 30], start=1):
        ws.column_dimensions[get_column_letter(j)].width = w
    ws.column_dimensions["A"].width = 26
    ws.sheet_view.showGridLines = False
    return ws


def build(registers, path, title):
    wb = Workbook()
    # Validations reference the hidden Lists sheet by address, so it can be created last.
    refs = _collect_refs(registers)
    for i, r in enumerate(registers):
        _data_sheet(wb, r, refs, first=(i == 0))
    _lists_sheet(wb, registers)
    _guide_sheet(wb, registers, title)
    wb.active = 1
    wb.save(path)


_REFS_CACHE = {}


def _collect_refs(registers):
    """Recompute the same refs _lists_sheet will produce (deterministic order)."""
    key = tuple(r.key for r in registers)
    if key in _REFS_CACHE:
        return _REFS_CACHE[key]
    refs, seen, col = {}, {}, 1
    for r in registers:
        for c in r.cols:
            if not c.options:
                continue
            k = tuple(c.options)
            if k not in seen:
                letter = get_column_letter(col)
                seen[k] = f"Lists!${letter}$1:${letter}${len(c.options)}"
                col += 1
            refs[(r.sheet, c.field)] = seen[k]
    _REFS_CACHE[key] = refs
    return refs


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(spec.ROOT, "templates", "registers")
    os.makedirs(out, exist_ok=True)
    build(spec.REGISTERS, os.path.join(out, "00_ALL_REGISTERS.xlsx"), "DGGI registers - data entry workbook")
    for r in spec.REGISTERS:
        build([r], os.path.join(out, spec.file_stem(r) + ".xlsx"), f"DGGI - {r.title}")
    print(f"Wrote {1 + len(spec.REGISTERS)} templates to {out}")


if __name__ == "__main__":
    main()
