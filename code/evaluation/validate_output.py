"""Contract checks for output.csv (README 'Before submitting' list). Usage: python3 code/evaluation/validate_output.py"""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPS = {"FINDING": {"REPORT_REMAINING_RECORD": "PRESENT", "REPORT_EXPOSED_PII": "PRESENT",
                   "REPORT_ACTIVE_DATA_FLOW": "ACTIVE", "REPORT_RESTORE_RISK": "ACTIVE"},
       "REMEDIATION": {"DISABLE_DATA_FLOW": "DISABLED", "BLOCK_RESTORE": "BLOCKED", "DELETE_RECORD": "ABSENT",
                       "REDACT_RECORD": "REDACTED", "ANONYMIZE_RECORD": "ANONYMIZED"},
       "VERIFICATION": {"VERIFY_RECORD_ABSENT": "ABSENT", "VERIFY_RECORD_PRESENT": "PRESENT",
                        "VERIFY_RECORD_REDACTED": "REDACTED", "VERIFY_RECORD_ANONYMIZED": "ANONYMIZED",
                        "VERIFY_DATA_FLOW_DISABLED": "DISABLED", "VERIFY_RESTORE_BLOCKED": "BLOCKED"}}
KEYS = {"step_no", "phase", "system_id", "resource_id", "operation", "state", "evidence_id"}


def main():
    ds = ROOT / "dataset"
    rows = list(csv.reader(open(ROOT / "output.csv", encoding="utf-8")))
    req = {r["case_id"]: r for r in csv.DictReader(open(ds / "deletion_requests.csv", encoding="utf-8"))}
    files = {r["file_id"]: r["captured_at"] for r in csv.DictReader(open(ds / "evidence_files.csv"))}
    ids = set(files) | {r["activity_id"] for r in csv.DictReader(open(ds / "system_activity.csv"))} \
        | {r["audit_id"] for r in csv.DictReader(open(ds / "user_audit_log.csv"))}
    errors, warnings = [], []
    if rows[0] != ["case_id", "deletion_status", "steps_json"]:
        errors.append("bad header")
    body = rows[1:]
    if [r[0] for r in body] != sorted(req, key=lambda c: int(c.split("_")[1])):
        errors.append("rows missing, extra, or not sorted by case_id")
    phase_rank = {"FINDING": 0, "REMEDIATION": 1, "VERIFICATION": 2}
    for case_id, status, raw in body:
        steps = json.loads(raw)
        if status not in ("COMPLETE", "INCOMPLETE", "NOT_APPLICABLE"):
            errors.append(f"{case_id}: bad status")
        if (status == "NOT_APPLICABLE") != (steps == []):
            errors.append(f"{case_id}: NOT_APPLICABLE must have [] and vice versa")
        if [s["step_no"] for s in steps] != list(range(1, len(steps) + 1)):
            errors.append(f"{case_id}: step numbers not consecutive")
        if [phase_rank[s["phase"]] for s in steps] != sorted(phase_rank[s["phase"]] for s in steps):
            errors.append(f"{case_id}: phases out of order")
        if status == "COMPLETE" and any(s["phase"] != "VERIFICATION" for s in steps):
            errors.append(f"{case_id}: COMPLETE may only contain verification")
        for s in steps:
            if set(s) != KEYS or OPS[s["phase"]].get(s["operation"]) != s["state"]:
                errors.append(f"{case_id}: invalid step {s}")
            cited = s["phase"] == "FINDING" or status == "COMPLETE"
            if cited and s["evidence_id"] not in ids:
                errors.append(f"{case_id}: missing/unknown evidence on {s['resource_id']}")
            if not cited and s["evidence_id"]:
                errors.append(f"{case_id}: future step must have empty evidence_id")
            if cited and files.get(s["evidence_id"], "") > req[case_id]["audit_at"]:
                warnings.append(f"{case_id}: {s['evidence_id']} file exported after audit_at (entry itself is earlier)")
    print(f"{len(body)} rows, {len(errors)} errors, {len(warnings)} warnings")
    for e in errors[:20]:
        print("ERROR", e)
    for w in warnings[:20]:
        print("WARN ", w)


if __name__ == "__main__":
    main()
