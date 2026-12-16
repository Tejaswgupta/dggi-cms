"""
Single source of truth for the Excel register templates.

Both generate_templates.py (builds the .xlsx files) and import_registers.py
(loads filled files into Supabase) read this module, so a template can never
drift from what the importer accepts.

Dropdown lists (groups, issue types, commissionerates, ...) are parsed straight
out of the app's TypeScript source at generation time, so they stay in step with
the UI.  If you add a column to a register in the app, add it here too and
re-run generate_templates.py.

Column types
  text    free text                         -> stored as-is
  date    DD-MM-YYYY                        -> 'YYYY-MM-DD'
  lakh    amount in Rs. LAKHS               -> stored as rupees (x 1,00,000), text
  select  dropdown (options required)       -> stored as-is (validated)
  group   Group A..F                        -> 'Group X' ("A" is accepted)
  sio     officer name or e-mail            -> uuid in `sio_field` + sio_name
  case    IR / Non-IR number of the case    -> linked_case_id (text)
  arrest  Arrest Register ID                -> linked_arrest_id (uuid)
  yesno   Yes / No
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TASKS = os.path.join(ROOT, "src", "app", "tasks")


# ── Pull dropdown lists out of the app source ────────────────────────────────

def _ts_array(path: str, name: str) -> list[str]:
    src = open(path, encoding="utf-8").read()
    m = re.search(r"const\s+" + re.escape(name) + r"\b[^=]*=\s*\[(.*?)\]\s*(?:as const)?\s*;", src, re.S)
    if not m:
        raise RuntimeError(f"{name} not found in {path}")
    return re.findall(r'"([^"]*)"', m.group(1))


GROUPS = _ts_array(os.path.join(ROOT, "src", "lib", "dggi-constants.ts"), "DGGI_GROUPS")
ISSUE_INVOLVED = _ts_array(os.path.join(ROOT, "src", "lib", "dggi-constants.ts"), "ISSUE_INVOLVED_OPTIONS")
_scn = os.path.join(TASKS, "SCNRegisterComponent.tsx")
SCN_ISSUE = _ts_array(_scn, "ISSUE_OPTIONS")
SCN_AUTHORITY = _ts_array(_scn, "ADJUDICATING_AUTHORITY_OPTIONS")
SCN_FORMATION = _ts_array(_scn, "COMMISSIONERATE_OPTIONS")
SCN_COMPETENCY = _ts_array(_scn, "COMPETENCY_OPTIONS")
SCN_STATUS = _ts_array(_scn, "ADJUDICATION_STATUS_OPTIONS")
SCN_APPEAL = _ts_array(_scn, "APPEAL_STAGE_OPTIONS")
_dg = os.path.join(TASKS, "DGGIComponent.tsx")
IR_CLOSURE = _ts_array(_dg, "IR_CLOSURE_OPTIONS")
NON_IR_CLOSURE = _ts_array(_dg, "NON_IR_CLOSURE_OPTIONS")
SOURCE = _ts_array(_dg, "SOURCE_OPTIONS")
MODE = _ts_array(_dg, "MODE_OPTIONS")
YES_NO = ["Yes", "No"]
ACTION = ["Allocated", "Transferred", "Closed"]
PROSECUTION_STATUS = ["Filed", "Not Filed", "Pending Sanction"]


@dataclass
class Col:
    field: str          # DB column (or logical name for sio/case/arrest types)
    header: str         # header shown in Excel (a trailing * is added if required)
    type: str = "text"
    required: bool = False
    options: list[str] | None = None
    help: str = ""
    example: str = ""
    width: int = 22


@dataclass
class Register:
    key: str            # stable id used on the command line
    sheet: str          # Excel sheet name (<=31 chars) - the importer matches on this
    title: str
    table: str
    cols: list[Col]
    id_scheme: str      # ir | nir | batch | closure | scn
    id_field_header: str = "Existing Register No."
    id_help: str = ""
    prefix: str = ""    # for id_scheme == batch
    sio_field: str = "sio"
    fixed: dict = field(default_factory=dict)
    needs_case_type: bool = False   # closure register: IR / Non-IR column
    about: str = ""


def _id_col(r_header: str, help_: str, example: str) -> Col:
    return Col("record_id", r_header, "text", False, None, help_, example, 24)


_LEGACY_ID_HELP = (
    "Leave BLANK for a new entry - the system numbers it automatically. "
    "Fill ONLY if this entry already has an official register number that must be kept."
)

SIO_HELP = "Officer's full name exactly as in the system, or their e-mail. Must be a user of the workspace."
CASE_HELP = "IR No. / Non-IR No. of the related case, exactly as in the IR / Non-IR register (e.g. 001/GST/2026-27). Optional."
GROUP_COL = Col("group", "Group", "group", True, GROUPS, "Group A to Group F", "Group A", 12)
SIO_COL = Col("sio", "SIO", "sio", True, None, SIO_HELP, "Anil Kumar", 24)
CASE_COL = Col("linked_case_id", "Linked Case No.", "case", False, None, CASE_HELP, "001/GST/2026-27", 22)


REGISTERS: list[Register] = [
    # ───────────────────────── Cases ─────────────────────────
    Register(
        key="ir", sheet="IR Register", title="Incident Report (IR) Register",
        table="dggi_records", id_scheme="ir", prefix="IR", sio_field="handling_io_sio",
        id_field_header="IR No.", id_help=_LEGACY_ID_HELP + " Format: 001/GST/2026-27",
        fixed={"is_ir": True},
        about="One row per IR case. Cases that are already closed should ALSO be listed in the Closure Register sheet.",
        cols=[
            _id_col("IR No.", _LEGACY_ID_HELP + " Format: 001/GST/2026-27", "012/GST/2025-26"),
            Col("date_of_ir", "IR Date", "date", True, None, "Date of the Incident Report", "14-08-2026", 14),
            Col("taxpayer_name", "Trade Name", "text", True, None, "Name of the taxpayer / entity", "M/s Example Traders Pvt Ltd", 30),
            Col("gstins", "GSTIN(s)", "text", False, None, "One or more GSTINs, comma separated", "27ABCDE1234F1Z5", 22),
            Col("file_no", "File No.", "text", False, None, "Office file number", "DGGI/MZU/INT/12/2026", 22),
            Col("intel_source", "Intel Source", "select", False, SOURCE, "Int / Group / STR", "Int", 12),
            Col("mode_of_initiation", "Mode of Initiation", "select", False, MODE, "How the enquiry was initiated", "Search", 14),
            Col("issue_involved", "Issue Involved", "select", False, ISSUE_INVOLVED, "Pick from list", "Fake ITC", 28),
            Col("detection_amount", "Detection (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS, e.g. 125.5 means Rs. 1,25,50,000", "125.5", 16),
            Col("recovery_itc", "Recovery ITC (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "10", 16),
            Col("recovery_cash", "Recovery Cash (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "5.25", 16),
            Col("bo_id", "BO ID", "text", False, None, "Back-office portal ID", "", 16),
            Col("digit_id", "DIGIT ID", "text", False, None, "DIGIT ID (e.g. 20251103132254-640)", "", 22),
            Col("latest_status", "Latest Status", "text", False, None, "Free text, e.g. Kept in Abeyance", "", 28),
            Col("closure_by", "Closure Type", "select", False, IR_CLOSURE, "ONLY if the case is already closed", "", 22),
            Col("closure_reason", "Closure Reason", "text", False, None, "ONLY if already closed", "", 28),
            GROUP_COL,
            Col("sio", "SIO", "sio", True, None, SIO_HELP, "Anil Kumar", 24),
        ],
    ),
    Register(
        key="non_ir", sheet="Non-IR Register", title="Non-IR Register",
        table="dggi_records", id_scheme="nir", prefix="NIR", sio_field="handling_io_sio",
        id_field_header="Non-IR No.", id_help=_LEGACY_ID_HELP + " Format: NIR-001-26-27",
        fixed={"is_ir": False},
        about="One row per Non-IR file. Already-closed files should ALSO be listed in the Closure Register sheet.",
        cols=[
            _id_col("Non-IR No.", _LEGACY_ID_HELP + " Format: NIR-001-26-27", "NIR-014-25-26"),
            Col("legacy_non_ir_no", "Legacy Register No.", "text", False, None, "Serial number from your old paper/Excel register", "57", 18),
            Col("date_of_non_ir", "Non-IR Date", "date", True, None, "Date of the Non-IR", "03-07-2026", 14),
            Col("taxpayer_name", "Trade Name", "text", True, None, "Name of the taxpayer / entity", "M/s Example Traders Pvt Ltd", 30),
            Col("gstins", "GSTIN(s)", "text", False, None, "One or more GSTINs, comma separated", "27ABCDE1234F1Z5", 22),
            Col("file_no", "File No.", "text", False, None, "Office file number", "DGGI/MZU/INT/12/2026", 22),
            Col("date_of_initiation", "Date of Initiation of File", "date", False, None, "", "03-07-2026", 14),
            Col("intel_source", "Intel Source", "select", False, SOURCE, "Int / Group / STR", "Group", 12),
            Col("mode_of_initiation", "Mode of Initiation", "select", False, MODE, "", "Summons", 14),
            Col("issue_involved", "Issue Involved", "select", False, ISSUE_INVOLVED, "Pick from list", "Fake ITC", 28),
            Col("latest_status", "Latest Status", "text", False, None, "Free text, e.g. Kept in Abeyance", "", 28),
            Col("closure_by", "Closure Type", "select", False, NON_IR_CLOSURE, "ONLY if already closed", "", 18),
            Col("closure_reason", "Closure Reason", "text", False, None, "ONLY if already closed", "", 28),
            Col("due_date", "Closure Date", "date", False, None, "ONLY if already closed", "", 14),
            GROUP_COL,
            Col("sio", "SIO", "sio", True, None, SIO_HELP, "Anil Kumar", 24),
        ],
    ),
    Register(
        key="closure", sheet="Closure Register", title="Closure Register",
        table="dggi_closure_records", id_scheme="closure", sio_field="handling_io_sio",
        id_field_header="Closure Report No.", needs_case_type=True,
        id_help=_LEGACY_ID_HELP + " Use the number printed on the closure report.",
        about="One row per closure report. Case Type decides which Closure Type values are valid.",
        cols=[
            _id_col("Closure Report No.", _LEGACY_ID_HELP + " Use the number printed on the closure report.", "DGGI/MZU/CR/FP/2025-26/004"),
            Col("is_ir", "Case Type", "select", True, ["IR", "Non-IR"], "IR or Non-IR", "IR", 10),
            Col("source_record_id", "IR / Non-IR No.", "text", False, None, "Number of the case being closed", "012/GST/2025-26", 22),
            Col("taxpayer_name", "Taxpayer / Entity", "text", True, None, "", "M/s Example Traders Pvt Ltd", 30),
            Col("gstins", "GSTIN(s)", "text", False, None, "", "27ABCDE1234F1Z5", 22),
            Col("file_no", "File No.", "text", False, None, "", "DGGI/MZU/INT/12/2026", 22),
            Col("closure_by", "Closure Type", "select", True, IR_CLOSURE + NON_IR_CLOSURE,
                "IR: " + " / ".join(IR_CLOSURE) + ".  Non-IR: " + " / ".join(NON_IR_CLOSURE), "Closed After Payment of Tax", 26),
            Col("closure_reason", "Closure Reason", "text", False, None, "Needed for most closure types", "", 30),
            Col("transferred_to", "Transferred To", "text", False, None, "Only for transfers", "", 22),
            Col("due_date", "Closure Date", "date", True, None, "Date of closure", "20-09-2026", 14),
            Col("issue_involved", "Issue Involved", "text", False, None, "", "", 26),
            Col("detection_amount", "Detection (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "", 16),
            Col("recovery_itc", "Recovery ITC (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "", 16),
            Col("recovery_cash", "Recovery Cash (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "", 16),
            Col("total_recovery", "Total Recovery (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "", 16),
            Col("digit_id", "DIGIT ID", "text", False, None, "", "", 22),
            Col("bo_id", "BO ID", "text", False, None, "", "", 16),
            GROUP_COL,
            Col("sio", "SIO", "sio", True, None, SIO_HELP, "Anil Kumar", 24),
        ],
    ),
    # ───────────────────────── Registers linked to cases ─────────────────────────
    Register(
        key="arrest", sheet="Arrest Register", title="Arrest Register",
        table="dggi_arrest_records", id_scheme="batch", prefix="ARR",
        id_help=_LEGACY_ID_HELP + " Format: ARR/001/26-27",
        cols=[
            _id_col("Arrest Register ID", _LEGACY_ID_HELP + " Format: ARR/001/26-27", "ARR/003/25-26"),
            CASE_COL,
            Col("file_no", "File No.", "text", False, None, "", "DGGI/MZU/INT/12/2026", 22),
            Col("arrested_name", "Name of Arrested Person", "text", True, None, "", "Ramesh Sharma", 26),
            Col("arrested_designation", "Designation", "text", False, None, "", "Director", 18),
            Col("arrested_age", "Age", "text", False, None, "", "46", 8),
            Col("date_of_arrest", "Date of Arrest", "date", True, None, "", "11-09-2026", 14),
            Col("financial_year", "Financial Year", "text", False, None, "", "2026-27", 12),
            Col("party_name", "Name of Party", "text", False, None, "Firm / company", "M/s Example Traders Pvt Ltd", 30),
            Col("unit_gstin", "GSTIN of Unit", "text", False, None, "", "27ABCDE1234F1Z5", 22),
            Col("amount_crore", "Amount (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "250", 16),
            Col("role_evidence", "Role in Evasion & Nature of Evidence", "text", False, None, "", "", 36),
            Col("relative_name", "Relative Name", "text", False, None, "", "", 22),
            Col("relative_address", "Relative Address", "text", False, None, "", "", 30),
            Col("relative_tel", "Relative Tel.", "text", False, None, "", "", 16),
            Col("prosecution_filed", "Whether Prosecution Filed", "select", False, YES_NO, "", "No", 14),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="scn", sheet="SCN Register", title="Show Cause Notice (SCN) Register",
        table="dggi_scn_records", id_scheme="scn",
        id_field_header="SCN No.", id_help="REQUIRED. The official SCN number as issued, e.g. 07/Grp-C/SIO/AK",
        about="SCN numbers are official identifiers, so the number you enter is kept exactly as typed.",
        cols=[
            Col("record_id", "SCN No.", "text", True, None, "REQUIRED. Official SCN number as issued", "07/Grp-C/SIO/AK", 24),
            CASE_COL,
            Col("date_of_scn", "Date of SCN", "date", True, None, "", "12-08-2026", 14),
            Col("noticee_name", "Name of Noticee", "text", True, None, "", "M/s Example Traders Pvt Ltd", 30),
            Col("gstin_pan", "GSTIN/PAN", "text", False, None, "", "27ABCDE1234F1Z5", 22),
            Col("demand_tax", "Demand - Tax (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "180", 16),
            Col("demand_penalty", "Demand - Penalty (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "180", 16),
            Col("demand_interest", "Demand - Interest (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "40", 16),
            Col("period_involved", "Period Involved (YY-YY)", "text", False, None, "", "21-22", 14),
            Col("last_date_oio", "Last Date of OIO", "date", False, None, "", "", 14),
            Col("issue", "Issue", "select", False, SCN_ISSUE, "", "ITC", 20),
            Col("adjudicating_authority", "Adjudicating Authority", "select", False, SCN_AUTHORITY, "", "", 30),
            Col("common_adjudicating_authority", "Common Adjudicating Authority", "select", False, YES_NO, "", "No", 14),
            Col("adjudication_formation", "Adjudication Formation", "select", False, SCN_FORMATION, "Commissionerate", "", 30),
            Col("file_no", "File No.", "text", False, None, "", "", 22),
            Col("division_and_range", "Division and Range", "text", False, None, "", "", 24),
            Col("din_no", "DIN No.", "text", False, None, "", "", 22),
            Col("date_uploading_bo", "Date of Uploading on BO Portal", "date", False, None, "", "", 14),
            Col("adjudication_status", "Adjudication Status", "select", False, SCN_STATUS, "", "Pending", 20),
            Col("appeal_stage", "Appeal Stage", "select", False, SCN_APPEAL, "Only if under appeal", "", 20),
            Col("competency", "Competency", "select", False, SCN_COMPETENCY, "", "SIO Competency", 18),
            Col("remarks", "Remarks", "text", False, None, "", "", 30),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="pa", sheet="Provisional Attachment", title="Provisional Attachment Register",
        table="dggi_provisional_attachment_records", id_scheme="batch", prefix="PAR",
        id_help=_LEGACY_ID_HELP + " Format: PAR/001/26-27",
        about="Value columns are in LAKHS. Leave 'Value - Total' blank to have it summed automatically.",
        cols=[
            _id_col("Attachment ID", _LEGACY_ID_HELP + " Format: PAR/001/26-27", "PAR/002/25-26"),
            CASE_COL,
            Col("person_name", "Name of Taxpayer", "text", True, None, "", "M/s Example Traders Pvt Ltd", 30),
            Col("gstin_pan", "GSTIN/PAN", "text", False, None, "", "27ABCDE1234F1Z5", 22),
            Col("person_status", "Status of Taxpayer", "text", False, None, "", "Proprietor", 18),
            Col("expected_liability", "Expected Liability (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "300", 16),
            Col("entity_gstin", "GSTIN of Entity", "text", False, None, "", "", 22),
            Col("issue_involved", "Issue Involved", "text", False, None, "", "", 26),
            Col("brief_description", "Brief Description", "text", False, None, "", "", 36),
            Col("date_of_attachment", "Date of Attachment", "date", True, None, "", "05-09-2026", 14),
            Col("value_immovable", "Value - Immovable Property (Rs. Lakhs)", "lakh", False, None, "", "", 16),
            Col("value_movable", "Value - Movable Property (Rs. Lakhs)", "lakh", False, None, "", "", 16),
            Col("value_shares", "Value - Share/Insurance/FD (Rs. Lakhs)", "lakh", False, None, "", "", 16),
            Col("value_bank", "Value - Bank A/c (Rs. Lakhs)", "lakh", False, None, "", "", 16),
            Col("bank_name", "Bank Name", "text", False, None, "", "", 20),
            Col("bank_account_no", "Bank A/c No.", "text", False, None, "", "", 20),
            Col("bank_ifsc", "Bank IFSC", "text", False, None, "", "", 14),
            Col("value_third_party", "Value - Third Party (Rs. Lakhs)", "lakh", False, None, "", "", 16),
            Col("value_others", "Value - Others (Rs. Lakhs)", "lakh", False, None, "", "", 16),
            Col("value_total", "Value - Total (Rs. Lakhs)", "lakh", False, None, "Leave blank to auto-sum the values above", "", 16),
            Col("investigation_completed", "Investigation Completed?", "text", False, None, "", "", 16),
            Col("scn_issued", "SCN Issued?", "select", False, YES_NO, "", "No", 12),
            Col("date_of_scn_issuance", "Date of SCN Issuance", "date", False, None, "", "", 14),
            Col("letter_issued", "Letter to Commissionerate?", "select", False, YES_NO, "", "", 12),
            Col("oio_issued", "OIO Issued?", "select", False, YES_NO, "", "", 12),
            Col("arrest", "Arrest", "select", False, YES_NO, "", "", 10),
            Col("date_of_release", "Date of Release of Attachment", "date", False, None, "", "", 14),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="pros_arrest", sheet="Prosecution (Arrest)", title="Prosecution Register - Arrest cases",
        table="dggi_prosecution_arrest_records", id_scheme="batch", prefix="PRA",
        id_help=_LEGACY_ID_HELP + " Format: PRA/001/26-27",
        cols=[
            _id_col("Prosecution ID", _LEGACY_ID_HELP + " Format: PRA/001/26-27", ""),
            Col("linked_arrest_id", "Arrest Register ID", "arrest", False, None,
                "ID of the matching entry in the Arrest Register (import Arrest Register first)", "ARR/003/25-26", 20),
            CASE_COL,
            Col("arrested_person_name", "Arrested Person", "text", True, None, "", "Ramesh Sharma", 26),
            Col("age", "Age", "text", False, None, "", "46", 8),
            Col("date_of_arrest", "Date of Arrest", "date", False, None, "", "11-09-2026", 14),
            Col("bail_status", "Bail Status", "select", False, ["Bail Given", "Bail Not Given"], "", "Bail Given", 16),
            Col("status_of_person", "Status", "select", False, ["On Bail", "In Custody", "Absconding", "Deceased"], "", "On Bail", 16),
            Col("amount_evaded_crore", "Amount Evaded (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "250", 16),
            Col("entity_name", "Entity Name", "text", False, None, "", "", 28),
            Col("gstin", "GSTIN", "text", False, None, "", "", 22),
            Col("brief_modus_operandi", "Modus Operandi", "text", False, None, "", "", 36),
            Col("prosecution_complaint_status", "Prosecution Status", "select", False, PROSECUTION_STATUS, "", "Pending Sanction", 18),
            Col("date_of_filing", "Date of Filing", "date", False, None, "Only if filed", "", 14),
            Col("reasons_not_filed", "Reasons if Not Filed", "text", False, None, "", "", 30),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="pros_non_arrest", sheet="Prosecution (Non-Arrest)", title="Prosecution Register - Non-Arrest cases",
        table="dggi_prosecution_non_arrest_records", id_scheme="batch", prefix="PRN",
        id_help=_LEGACY_ID_HELP + " Format: PRN/001/26-27",
        cols=[
            _id_col("Prosecution ID", _LEGACY_ID_HELP + " Format: PRN/001/26-27", ""),
            CASE_COL,
            Col("person_name", "Accused Person", "text", True, None, "", "Ramesh Sharma", 26),
            Col("age", "Age", "text", False, None, "", "46", 8),
            Col("date_of_prosecution_sanction_order", "Date of Prosecution Sanction Order", "date", False, None, "", "", 16),
            Col("amount_evaded_crore", "Amount Evaded (Rs. Lakhs)", "lakh", False, None, "Amount in LAKHS", "250", 16),
            Col("entity_name", "Entity Name", "text", False, None, "", "", 28),
            Col("gstin", "GSTIN", "text", False, None, "", "", 22),
            Col("brief_modus_operandi", "Modus Operandi", "text", False, None, "", "", 36),
            Col("prosecution_complaint_status", "Prosecution Status", "select", False, PROSECUTION_STATUS, "", "Filed", 18),
            Col("date_of_filing", "Date of Filing", "date", False, None, "Only if filed", "", 14),
            Col("reasons_not_filed", "Reasons if Not Filed", "text", False, None, "", "", 30),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="seizure", sheet="Seizure Register", title="Seizure Register",
        table="dggi_seizure_records", id_scheme="batch", prefix="SZR",
        id_help=_LEGACY_ID_HELP + " Format: SZR/001/26-27",
        cols=[
            _id_col("Seizure Sr. No.", _LEGACY_ID_HELP + " Format: SZR/001/26-27", ""),
            CASE_COL,
            Col("entity_name", "Taxpayer Name", "text", True, None, "", "M/s Example Traders Pvt Ltd", 30),
            Col("seizure_details", "Seizure Details (Quantity, Amt etc)", "text", False, None, "", "200 kg raw material, Rs. 4.5 L cash", 36),
            Col("date_of_seizure", "Seizure Date", "date", True, None, "", "02-09-2026", 14),
            Col("scn_issued", "Whether SCN Issued", "select", False, YES_NO, "", "No", 12),
            Col("date_of_scn_issuance", "Date of SCN", "date", False, None, "", "", 14),
            Col("latest_status", "Latest Status", "text", False, None, "", "", 30),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="alert", sheet="Alert Circular", title="Alert Circular Register",
        table="dggi_alert_circular_records", id_scheme="batch", prefix="ALC",
        id_help=_LEGACY_ID_HELP + " Format: ALC/001/26-27",
        cols=[
            _id_col("Alert Circular ID", _LEGACY_ID_HELP + " Format: ALC/001/26-27", ""),
            CASE_COL,
            Col("alert_circular_no_date", "Alert Circular No. & Date", "text", True, None, "", "AC/12/2026 dt. 01-08-2026", 28),
            Col("gstin", "GSTIN", "text", False, None, "", "27ABCDE1234F1Z5", 22),
            Col("legal_trade_name", "Taxpayer Name", "text", False, None, "", "M/s Example Traders Pvt Ltd", 30),
            Col("jurisdiction", "Jurisdiction", "select", False, ["State", "Centre"], "", "Centre", 12),
            Col("docs_shared", "Docs Shared (Y/N)", "select", False, ["Y", "N"], "", "Y", 12),
            Col("scn_ruds_shared", "SCN+RUDs Shared (Y/N)", "select", False, ["Y", "N"], "", "N", 12),
            Col("remarks", "Remarks", "text", False, None, "", "", 30),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="mo", sheet="Modus Operandi", title="Modus Operandi Register",
        table="dggi_modus_operandi_records", id_scheme="batch", prefix="MOC",
        id_help=_LEGACY_ID_HELP + " Format: MOC/001/26-27",
        cols=[
            _id_col("Modus Operandi ID", _LEGACY_ID_HELP + " Format: MOC/001/26-27", ""),
            CASE_COL,
            Col("brief_facts", "Brief Facts & How Detected", "text", True, None, "", "", 40),
            Col("methodology", "Methodology Employed", "text", False, None, "", "", 40),
            Col("gst_law_provision", "Relevant GST Law Provision", "text", False, None, "", "Sec. 16(2)(c) CGST Act", 28),
            Col("cases_booked_amounts", "Cases Booked & Amounts", "text", False, None, "", "", 30),
            Col("widespread_evasion", "Widespread Evasion Details", "text", False, None, "", "", 30),
            Col("board_clarification", "Clarification by Board", "text", False, None, "", "", 30),
            Col("court_advance_rulings", "Court / Advance Rulings", "text", False, None, "", "", 30),
            Col("other_info", "Other Relevant Info", "text", False, None, "", "", 30),
            GROUP_COL, SIO_COL,
        ],
    ),
    # ───────────────────────── Intelligence ─────────────────────────
    Register(
        key="str", sheet="STR Register", title="STR Register",
        table="dggi_str_records", id_scheme="batch", prefix="STR",
        id_help=_LEGACY_ID_HELP + " Format: STR/001/26-27",
        cols=[
            _id_col("STR ID", _LEGACY_ID_HELP + " Format: STR/001/26-27", ""),
            CASE_COL,
            Col("str_reference_no", "STR Reference No.", "text", True, None, "", "STR/2026/0045", 22),
            Col("date_of_receipt", "Date of STR", "date", True, None, "", "10-08-2026", 14),
            Col("entity_name", "Taxpayer Name", "text", False, None, "", "M/s Example Traders Pvt Ltd", 30),
            Col("gstin", "GSTIN", "text", False, None, "", "27ABCDE1234F1Z5", 22),
            Col("amount_involved", "Amount Involved", "text", False, None, "Free text, as in the STR", "Rs. 2.4 Cr", 18),
            Col("nature_of_offence", "Nature of Offence", "text", False, None, "", "", 28),
            Col("fiu_reference_no", "FIU Reference No.", "text", False, None, "", "", 22),
            Col("action_taken", "Action Taken", "text", False, None, "", "", 28),
            Col("status", "Status", "text", False, None, "", "", 18),
            Col("remarks", "Remarks", "text", False, None, "", "", 30),
            GROUP_COL, SIO_COL,
        ],
    ),
    Register(
        key="rapid", sheet="Intel - RAPID", title="Intelligence - RAPID Register",
        table="dggi_intel_rapid_records", id_scheme="batch", prefix="RPD",
        id_help=_LEGACY_ID_HELP + " Format: RPD/001/26-27",
        cols=[
            _id_col("RAPID Entry ID", _LEGACY_ID_HELP + " Format: RPD/001/26-27", ""),
            Col("rapid_id", "RAPID ID", "text", True, None, "ID printed by the RAPID portal", "RAPID/2026/7741", 20),
            Col("file_no_ref_id", "F. No./Reference ID", "text", False, None, "", "", 22),
            Col("date_of_receipt", "Date of RAPID", "date", True, None, "", "04-08-2026", 14),
            Col("receipt_mode", "Receipt Mode", "text", False, None, "", "Email", 16),
            Col("received_against_entity", "Received Against/Entity", "text", False, None, "", "M/s Example Traders Pvt Ltd", 30),
            Col("nature_gist", "Nature/Gist of Reference", "text", False, None, "", "", 40),
            Col("sender_email", "Email", "text", False, None, "", "", 24),
            Col("sender_mobile", "Mobile", "text", False, None, "", "", 14),
            Col("action_taken", "Action Taken", "select", False, ACTION, "", "Allocated", 14),
            Col("assigned_group", "Allocated To", "group", False, GROUPS, "Group the reference was allocated to", "Group B", 14),
            Col("transferred_to", "Transferred To", "text", False, None, "Only if Action Taken = Transferred", "", 22),
            Col("date_of_action_taken", "Date of Allocation", "date", False, None, "", "", 14),
            Col("sio", "Delegated to IO/SIO", "sio", False, None, SIO_HELP, "", 24),
        ],
    ),
    Register(
        key="other_intel", sheet="Intel - Other Source", title="Intelligence - Other Source Register",
        table="dggi_intel_other_source_records", id_scheme="batch", prefix="IOS",
        id_help=_LEGACY_ID_HELP + " Format: IOS/001/26-27",
        cols=[
            _id_col("Entry ID", _LEGACY_ID_HELP + " Format: IOS/001/26-27", ""),
            CASE_COL,
            Col("source_name", "Source", "select", True, ["HQ", "SNU", "Complainant"], "", "HQ", 14),
            Col("e_office_ref_no", "e-Office Ref. No.", "text", False, None, "", "", 22),
            Col("reference_no", "Reference No.", "text", False, None, "", "", 22),
            Col("date_of_receipt", "Date of Receipt", "date", True, None, "", "04-08-2026", 14),
            Col("nature_of_intel", "Nature of Intel", "text", False, None, "", "", 36),
            Col("entity_name", "Entity Name", "text", False, None, "", "", 30),
            Col("gstin", "GSTIN", "text", False, None, "", "", 22),
            Col("action_taken", "Action Taken", "select", False, ACTION, "", "Allocated", 14),
            Col("assigned_group", "Allocated To", "group", False, GROUPS, "", "Group B", 14),
            Col("transferred_to", "Transferred To", "text", False, None, "Only if Action Taken = Transferred", "", 22),
            Col("date_of_action_taken", "Date of Allocation", "date", False, None, "", "", 14),
            Col("sio", "Delegated to IO/SIO", "sio", False, None, SIO_HELP, "", 24),
            Col("remarks", "Remarks", "text", False, None, "", "", 30),
        ],
    ),
]

BY_KEY = {r.key: r for r in REGISTERS}
BY_SHEET = {r.sheet: r for r in REGISTERS}

# Order in which to import (cases first, then things that link to them).
IMPORT_ORDER = ["ir", "non_ir", "closure", "arrest", "pros_arrest", "pros_non_arrest", "scn", "pa",
                "seizure", "alert", "mo", "str", "rapid", "other_intel"]


def file_stem(r: Register) -> str:
    n = list(BY_KEY).index(r.key) + 1
    return f"{n:02d}_{re.sub(r'[^A-Za-z0-9]+', '_', r.title).strip('_')}"


def header_text(c: Col) -> str:
    return c.header + (" *" if c.required else "")
