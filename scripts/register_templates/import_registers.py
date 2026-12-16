"""
Import filled-in register templates (see generate_templates.py) into Supabase.

Safe by default: without --commit nothing is written - the file is fully validated
(types, dropdown values, SIO names, linked cases, duplicates) and a report is printed.
Any validation error blocks the whole commit unless --skip-bad-rows is given.

    # 1. check the file(s)           (needs scripts/.env: SUPABASE_URL, SERVICE_ROLE_KEY)
    python3 scripts/register_templates/import_registers.py filled.xlsx --workspace-id <uuid>
    # 2. load them
    python3 scripts/register_templates/import_registers.py filled.xlsx --workspace-id <uuid> --commit

Other options
    --only ir,arrest      limit to some registers (keys: see spec.py / --list)
    --offline             validate the workbook only; no database access at all
    --skip-bad-rows       commit the good rows, report the bad ones
    --force               allow re-importing a file that was already committed
    --list                print register keys and exit

Behaviour
  * Registers are imported in dependency order (cases -> closures -> arrests -> prosecutions ...)
    even if they arrive in different files.
  * 'Existing Register No.' filled & already in the DB  -> row skipped (so re-runs are harmless).
  * 'Existing Register No.' blank -> a number is generated with the app's own sequence functions
    (same RPCs the UI calls), using the financial year of the record's date.
  * Amounts are entered in Rs. LAKHS in Excel and stored in rupees, as the app does.
  * After a commit, <file>.import-result.csv lists the number given to every row.
  * Run scripts/recompute-deadlines.sh afterwards so deadlines / alerts pick up the new rows.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import openpyxl

sys.path.insert(0, os.path.dirname(__file__))
import spec  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, ".import_state.json")
IMPORTED_BY = "Excel import"
CHUNK = 100

# Which date decides the financial year used when a number is generated.
FY_FIELD = {
    "ir": "date_of_ir", "non_ir": "date_of_non_ir", "closure": "due_date", "arrest": "date_of_arrest",
    "pa": "date_of_attachment", "seizure": "date_of_seizure", "str": "date_of_receipt",
    "rapid": "date_of_receipt", "other_intel": "date_of_receipt",
}


# ───────────────────────────── value parsing ─────────────────────────────

class RowError(Exception):
    pass


def _blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def p_text(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, (datetime, date)):
        v = (v.date() if isinstance(v, datetime) else v).strftime("%d-%m-%Y")
    return str(v).strip()


def p_date(v):
    if isinstance(v, datetime):
        d = v.date()
    elif isinstance(v, date):
        d = v
    elif isinstance(v, (int, float)):
        try:
            d = openpyxl.utils.datetime.from_excel(v).date()
        except Exception:
            raise RowError(f"'{v}' is not a date")
    else:
        s = str(v).strip()
        for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%d-%m-%y", "%d/%m/%y"):
            try:
                d = datetime.strptime(s, fmt).date()
                break
            except ValueError:
                pass
        else:
            raise RowError(f"'{s}' is not a valid date - use DD-MM-YYYY")
    if not (1990 <= d.year <= 2100):
        raise RowError(f"date {d.isoformat()} looks wrong (year {d.year})")
    return d.isoformat()


def p_lakh(v):
    """Rs. lakhs in -> rupees (as text) out."""
    if isinstance(v, (int, float)):
        d = Decimal(str(v))
    else:
        s = re.sub(r"(?i)rs\.?|inr|₹|lakhs?|lacs?|,|\s", "", str(v))
        try:
            d = Decimal(s)
        except InvalidOperation:
            raise RowError(f"'{v}' is not a number - enter the amount in lakhs, e.g. 125.5")
    if d < 0:
        raise RowError("amount cannot be negative")
    rupees = (d * 100000).quantize(Decimal("0.01"))
    return format(rupees.normalize(), "f")


def p_group(v):
    s = str(v).strip().lower().replace("group", "").replace("-", "").replace(".", "").strip()
    for g in spec.GROUPS:
        if g.split()[-1].lower() == s:
            return g
    raise RowError(f"group '{v}' is not valid - use one of {', '.join(spec.GROUPS)}")


def p_select(v, options):
    s = str(v).strip()
    low = {o.lower(): o for o in options}
    if s.lower() in low:
        return low[s.lower()]
    if set(options) == {"Yes", "No"} and s.lower() in ("y", "n"):
        return "Yes" if s.lower() == "y" else "No"
    if set(options) == {"Y", "N"} and s.lower() in ("yes", "no"):
        return "Y" if s.lower() == "yes" else "N"
    raise RowError(f"'{s}' is not an allowed value (allowed: {' | '.join(options) if len(options) <= 10 else 'see dropdown'})")


# ───────────────────────────── workbook reading ─────────────────────────────

def norm_header(h):
    return re.sub(r"\s+", " ", str(h or "").replace("*", "")).strip().lower()


def read_sheet(ws, reg):
    """Return (rows, problems). rows = [(excel_row, {field: raw_value})]."""
    problems = []
    header = [norm_header(c.value) for c in ws[1]]
    idx = {}
    for col in reg.cols:
        h = norm_header(col.header)
        if h in header:
            idx[col.field] = header.index(h)
        elif col.required:
            problems.append(f"[{reg.sheet}] required column '{col.header}' is missing from row 1 - was the header edited?")
    if problems:
        return [], problems
    rows = []
    for r_i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        raw = {f: (row[i] if i < len(row) else None) for f, i in idx.items()}
        if all(_blank(v) for v in raw.values()):
            continue
        rows.append((r_i, raw))
    return rows, problems


# ───────────────────────────── database access ─────────────────────────────

class DB:
    def __init__(self, workspace_id):
        from dotenv import load_dotenv
        from supabase import create_client
        load_dotenv(os.path.join(HERE, "..", ".env"))
        try:
            self.sb = create_client(os.environ["SUPABASE_URL"], os.environ["SERVICE_ROLE_KEY"])
        except KeyError as e:
            raise SystemExit(f"Missing {e} - set SUPABASE_URL and SERVICE_ROLE_KEY in scripts/.env")
        self.ws = workspace_id

    def fetch_all(self, table, cols, ws_col="workspace_id"):
        out, start = [], 0
        while True:
            res = self.sb.table(table).select(cols).eq(ws_col, self.ws).range(start, start + 999).execute()
            out += res.data
            if len(res.data) < 1000:
                return out
            start += 1000

    def users(self):
        return self.fetch_all("votum_users", "id,name,email,dggi_role")

    def record_ids(self, table):
        return {r["record_id"] for r in self.fetch_all(table, "record_id") if r.get("record_id")}

    def arrest_uuid_map(self):
        return {r["record_id"]: r["id"] for r in self.fetch_all("dggi_arrest_records", "id,record_id") if r.get("record_id")}

    def next_seq(self, prefix, fy):
        return self.sb.rpc("next_seq_val", {"p_workspace_id": self.ws, "p_prefix": prefix, "p_fy": fy}).execute().data

    def next_batch(self, prefix, fy_short, n):
        return self.sb.rpc("next_record_ids_batch", {
            "p_workspace_id": self.ws, "p_prefix": prefix, "p_fy": fy_short, "p_n": n, "p_separator": "/",
        }).execute().data

    def insert(self, table, rows):
        return self.sb.table(table).insert(rows).execute().data


def fy_short(iso):  # '2026-07-03' -> '26-27'
    y, m = int(iso[:4]), int(iso[5:7])
    s = y if m >= 4 else y - 1
    return f"{s % 100:02d}-{(s + 1) % 100:02d}"


def fy_full(iso):   # '2026-07-03' -> '2026-27'
    y, m = int(iso[:4]), int(iso[5:7])
    s = y if m >= 4 else y - 1
    return f"{s}-{(s + 1) % 100:02d}"


# ───────────────────────────── validation ─────────────────────────────

class Ctx:
    def __init__(self, db, workspace_id, offline):
        self.db, self.ws, self.offline = db, workspace_id, offline
        self.users_by_key = {}
        self.ambiguous = set()
        self.case_ids = set()       # IR / Non-IR numbers known (DB + this run)
        self.arrest_ids = set()
        self.existing = {}          # table -> set(record_id)
        if not offline:
            for u in db.users():
                for k in (u.get("name"), u.get("email")):
                    if k:
                        k = k.strip().lower()
                        if k in self.users_by_key and self.users_by_key[k]["id"] != u["id"]:
                            self.ambiguous.add(k)
                        self.users_by_key[k] = u
            self.case_ids = db.record_ids("dggi_records")
            self.arrest_ids = db.record_ids("dggi_arrest_records")

    def existing_ids(self, table):
        if self.offline:
            return set()
        if table not in self.existing:
            self.existing[table] = self.db.record_ids(table)
        return self.existing[table]


def build_row(reg, raw, ctx):
    """Return (payload, warnings). Raises RowError with every problem found."""
    errs, warns, p = [], [], {}
    is_ir_closure = None
    if reg.needs_case_type:
        try:
            is_ir_closure = p_select(raw["is_ir"], ["IR", "Non-IR"]) == "IR" if not _blank(raw.get("is_ir")) else None
        except RowError:
            is_ir_closure = None
    for c in reg.cols:
        v = raw.get(c.field)
        if _blank(v):
            if c.required:
                errs.append(f"'{c.header}' is required")
            continue
        try:
            if c.type == "text":
                p[c.field] = p_text(v)
            elif c.type == "date":
                p[c.field] = p_date(v)
            elif c.type == "lakh":
                p[c.field] = p_lakh(v)
            elif c.type == "group":
                p[c.field] = p_group(v)
            elif c.type == "select":
                opts = c.options
                if reg.key == "closure" and c.field == "closure_by" and is_ir_closure is not None:
                    opts = spec.IR_CLOSURE if is_ir_closure else spec.NON_IR_CLOSURE
                val = p_select(v, opts)
                p[c.field] = (val == "IR") if (reg.key == "closure" and c.field == "is_ir") else val
            elif c.type == "sio":
                key = str(v).strip().lower()
                if ctx.offline:
                    p[reg.sio_field], p["sio_name"] = None, str(v).strip()
                elif key in ctx.ambiguous:
                    raise RowError(f"'{v}' matches more than one user - use the e-mail address instead")
                elif key not in ctx.users_by_key:
                    raise RowError(f"officer '{v}' not found among the workspace users (check spelling or use e-mail)")
                else:
                    u = ctx.users_by_key[key]
                    p[reg.sio_field], p["sio_name"] = u["id"], u["name"]
            elif c.type == "case":
                p[c.field] = p_text(v)
                if not ctx.offline and p[c.field] not in ctx.case_ids:
                    warns.append(f"linked case '{p[c.field]}' not found in IR/Non-IR register (kept as typed)")
            elif c.type == "arrest":
                p["_arrest_ref"] = p_text(v)
                if not ctx.offline and p["_arrest_ref"] not in ctx.arrest_ids:
                    errs.append(f"Arrest Register ID '{p['_arrest_ref']}' not found - import the Arrest Register first")
        except RowError as e:
            errs.append(f"'{c.header}': {e}")
    # closure-specific
    if reg.key == "closure" and p.get("source_record_id") and not ctx.offline and p["source_record_id"] not in ctx.case_ids:
        warns.append(f"case '{p['source_record_id']}' not found in IR/Non-IR register")
    if reg.key == "ir" and p.get("closure_by") and not p.get("closure_reason") and p["closure_by"] != "Closed After Payment of Tax":
        warns.append("closed case without a closure reason")
    # derived fields
    if reg.key == "ir" and p.get("date_of_ir"):
        p["date_of_initiation"] = p["date_of_ir"]
    if reg.key == "pa" and "value_total" not in p:
        vals = [Decimal(p[k]) for k in ("value_immovable", "value_movable", "value_shares", "value_bank",
                                        "value_third_party", "value_others") if p.get(k)]
        if vals:
            p["value_total"] = format(sum(vals).normalize(), "f")
    if errs:
        raise RowError("; ".join(errs))
    p.update(reg.fixed)
    if reg.key == "closure":
        p.setdefault("is_ir", True)
    return p, warns


# ───────────────────────────── ID generation + insert ─────────────────────────────

def assign_ids(db, reg, items):
    """items: list of dict(payload=...) lacking record_id. Mutates payloads."""
    need = [it for it in items if not it["payload"].get("record_id")]
    if not need:
        return
    fy_field = FY_FIELD.get(reg.key)
    today = date.today().isoformat()
    def fy_date(it):
        return it["payload"].get(fy_field) or today if fy_field else today
    need.sort(key=fy_date)  # oldest first, so legacy numbering follows chronology
    if reg.id_scheme == "ir":
        for it in need:
            fy = fy_full(fy_date(it))
            it["payload"]["record_id"] = f"{int(db.next_seq('IR', fy)):03d}/GST/{fy}"
    elif reg.id_scheme == "nir":
        for it in need:
            fy = fy_short(fy_date(it))
            it["payload"]["record_id"] = f"NIR-{int(db.next_seq('NIR', fy)):03d}-{fy}"
    elif reg.id_scheme == "closure":
        for it in need:
            p = it["payload"]
            if not p["is_ir"]:
                fy = fy_short(fy_date(it))
                p["record_id"] = f"CNR-{int(db.next_seq('CNR', fy)):03d}-{fy}"
            else:
                fp = p.get("closure_by") == "Closed After Payment of Tax"
                fy = fy_full(fy_date(it))
                seq = f"{int(db.next_seq('CR_FP' if fp else 'CR_NSP', fy)):03d}"
                p["record_id"] = f"DGGI/MZU/CR/FP/{fy}/{seq}" if fp else f"DGGI/MZU/CR-NSP-{fy}/{seq}"
    elif reg.id_scheme == "batch":
        by_fy = defaultdict(list)
        for it in need:
            by_fy[fy_short(fy_date(it))].append(it)
        for fy, group in sorted(by_fy.items()):
            ids = db.next_batch(reg.prefix, fy, len(group))
            if len(ids) != len(group):
                raise RuntimeError(f"ID generator returned {len(ids)} ids for {len(group)} rows")
            for it, rid in zip(group, ids):
                it["payload"]["record_id"] = rid
    else:
        raise RuntimeError(f"{reg.sheet}: no ID scheme for blank IDs")


# ───────────────────────────── main ─────────────────────────────

def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def load_state():
    try:
        return json.load(open(STATE_FILE))
    except (OSError, ValueError):
        return {}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--workspace-id")
    ap.add_argument("--commit", action="store_true")
    ap.add_argument("--only", help="comma-separated register keys")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--skip-bad-rows", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()

    if a.list:
        for r in spec.REGISTERS:
            print(f"{r.key:16} {r.sheet:28} -> {r.table}")
        return
    if not a.files:
        ap.error("give at least one .xlsx file")
    if a.commit and a.offline:
        ap.error("--commit cannot be combined with --offline")
    if not a.offline and not a.workspace_id:
        ap.error("--workspace-id is required (or use --offline to only validate the file)")
    only = set(a.only.split(",")) if a.only else None
    if only and not only <= set(spec.BY_KEY):
        ap.error(f"unknown register key(s): {', '.join(only - set(spec.BY_KEY))}")

    # 1. read all sheets
    work = defaultdict(list)   # key -> [(file, excel_row, raw)]
    problems, seen_sheets = [], defaultdict(list)
    for f in a.files:
        wb = openpyxl.load_workbook(f, data_only=True)
        for ws in wb.worksheets:
            reg = spec.BY_SHEET.get(ws.title)
            if not reg or (only and reg.key not in only):
                continue
            rows, probs = read_sheet(ws, reg)
            problems += [f"{os.path.basename(f)}: {p}" for p in probs]
            work[reg.key] += [(f, r, raw) for r, raw in rows]
            seen_sheets[reg.key].append(f)
    if not work and not problems:
        raise SystemExit("No data rows found in any recognised sheet.")

    db = None if a.offline else DB(a.workspace_id)
    ctx = Ctx(db, a.workspace_id, a.offline)

    # case numbers typed in this run count as known cases for link checks
    for k in ("ir", "non_ir"):
        for _, _, raw in work.get(k, []):
            if not _blank(raw.get("record_id")):
                ctx.case_ids.add(p_text(raw["record_id"]))
    for _, _, raw in work.get("arrest", []):
        if not _blank(raw.get("record_id")):
            ctx.arrest_ids.add(p_text(raw["record_id"]))

    # 2. validate
    plan = {}
    summary = []
    warnings = []
    for key in spec.IMPORT_ORDER:
        if key not in work:
            continue
        reg = spec.BY_KEY[key]
        good, bad, skipped, in_file = [], 0, 0, set()
        existing = ctx.existing_ids(reg.table)
        for f, r, raw in work[key]:
            tag = f"{os.path.basename(f)} / {reg.sheet} / row {r}"
            try:
                payload, warns = build_row(reg, raw, ctx)
            except RowError as e:
                problems.append(f"{tag}: {e}")
                bad += 1
                continue
            rid = payload.get("record_id")
            if rid:
                if rid in in_file:
                    problems.append(f"{tag}: register number '{rid}' appears more than once in the file")
                    bad += 1
                    continue
                in_file.add(rid)
                if rid in existing:
                    skipped += 1
                    warnings.append(f"{tag}: '{rid}' already exists in the database - skipped")
                    continue
            elif reg.id_scheme == "scn":
                problems.append(f"{tag}: SCN No. is required")
                bad += 1
                continue
            warnings += [f"{tag}: {w}" for w in warns]
            good.append({"file": f, "row": r, "payload": payload})
        plan[key] = good
        summary.append((reg.sheet, len(work[key]), len(good), skipped, bad))

    print(f"\n{'Register':28} {'rows':>6} {'to import':>10} {'exists':>7} {'errors':>7}")
    for s in summary:
        print(f"{s[0]:28} {s[1]:6} {s[2]:10} {s[3]:7} {s[4]:7}")
    if warnings:
        print(f"\nWARNINGS ({len(warnings)}):")
        for w in warnings[:200]:
            print("  -", w)
    if problems:
        print(f"\nERRORS ({len(problems)}):")
        for p in problems[:500]:
            print("  x", p)
        if len(problems) > 500:
            print(f"  ... and {len(problems) - 500} more")

    if not a.commit:
        print("\nDry run - nothing written." + ("  Re-run with --commit to import." if not problems else "  Fix the errors above first."))
        sys.exit(1 if problems else 0)
    if problems and not a.skip_bad_rows:
        raise SystemExit("\nErrors found - nothing imported. Fix the file (or use --skip-bad-rows).")

    # 3. guard against double import
    state = load_state()
    digests = {f: sha(f) for f in a.files}
    for f, d in digests.items():
        if d in state and not a.force:
            raise SystemExit(f"\n{os.path.basename(f)} was already imported on {state[d]['at']}. Use --force to import it again.")

    # 4. commit
    results = defaultdict(list)  # file -> [(sheet,row,record_id,status)]
    try:
        arrest_map = None
        for key in spec.IMPORT_ORDER:
            items = plan.get(key)
            if not items:
                continue
            reg = spec.BY_KEY[key]
            assign_ids(db, reg, items)
            if key == "pros_arrest":
                arrest_map = db.arrest_uuid_map()
            rows = []
            for it in items:
                p = {k: v for k, v in it["payload"].items() if not k.startswith("_")}
                ref = it["payload"].get("_arrest_ref")
                if ref:
                    p["linked_arrest_id"] = arrest_map.get(ref)
                p["workspace_id"] = a.workspace_id
                p["created_by_name"] = IMPORTED_BY
                rows.append(p)
            for i in range(0, len(rows), CHUNK):
                db.insert(reg.table, rows[i:i + CHUNK])
                for it in items[i:i + CHUNK]:
                    results[it["file"]].append((reg.sheet, it["row"], it["payload"]["record_id"], "imported"))
            print(f"  imported {len(rows):4} -> {reg.table}")
    finally:
        for f, res in results.items():
            out = os.path.splitext(f)[0] + ".import-result.csv"
            with open(out, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["sheet", "excel_row", "register_no", "status"])
                w.writerows(res)
            print(f"  result log: {out}")
    state.update({d: {"file": os.path.basename(f), "at": datetime.now().isoformat(timespec="seconds")} for f, d in digests.items()})
    json.dump(state, open(STATE_FILE, "w"), indent=2)
    print("\nDone. Now run scripts/recompute-deadlines.sh so deadlines and alerts include the new rows.")


if __name__ == "__main__":
    main()
