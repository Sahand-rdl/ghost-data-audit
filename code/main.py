"""Ghost Data deletion-audit agent.

Usage: python3 code/main.py [--no-llm] [--input dataset/deletion_requests.csv] [--output output.csv]
"""
import argparse
import csv
import json
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parent
ROOT = CODE.parent
sys.path.insert(0, str(CODE))

import evidence  # noqa: E402
import intent  # noqa: E402
from engine import Auditor  # noqa: E402

HEADER = ["case_id", "deletion_status", "steps_json"]


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_auditor(dataset, use_vision=True):
    vision_dir = CODE / "cache" / "vision" if use_vision else None
    obs, scopes, manifest = evidence.load_evidence(dataset, vision_dir=vision_dir)
    auditor = Auditor(read_csv(dataset / "user_identities.csv"), read_csv(dataset / "user_audit_log.csv"),
                      read_csv(dataset / "system_activity.csv"), obs, scopes,
                      {k: v["captured_at"] for k, v in manifest.items()},
                      read_csv(dataset / "deletion_rules.csv"))
    # Account windows are shared across all requests, so resolve them over every known request at once.
    auditor.assign_accounts(read_csv(dataset / "deletion_requests.csv") + read_csv(dataset / "sample_deletion_requests.csv"))
    return auditor


def case_number(case_id):
    return int(case_id.split("_")[1])


def run(cases, auditor, llm=None):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as pool:  # intent calls are independent and I/O bound
        intents = list(pool.map(lambda c: intent.classify(c["request_text"], llm), cases))
    rows = []
    for case, (authorized, _) in zip(cases, intents):
        try:
            if not authorized:
                rows.append((case["case_id"], "NOT_APPLICABLE", []))
                continue
            status, steps = auditor.audit(case)
            rows.append((case["case_id"], status, steps))
        except Exception as exc:  # never drop a row
            print(f"[main] {case['case_id']} failed: {exc}")
            rows.append((case["case_id"], "INCOMPLETE", []))
    return sorted(rows, key=lambda r: case_number(r[0]))


def write_output(rows, path):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        for case_id, status, steps in rows:
            w.writerow([case_id, status, json.dumps(steps, separators=(",", ":"), ensure_ascii=False)])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(ROOT / "dataset" / "deletion_requests.csv"))
    ap.add_argument("--output", default=str(ROOT / "output.csv"))
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()
    dataset = ROOT / "dataset"
    llm = None
    if not args.no_llm:
        from llm import LLM
        llm = LLM.from_env(ROOT)
    if llm:
        import vision
        vision.ensure_extracted(llm, dataset)
    auditor = build_auditor(dataset)
    rows = run(read_csv(args.input), auditor, llm)
    write_output(rows, args.output)
    if llm:
        llm.write_usage_report(CODE / "evaluation" / "usage_report.md", len(rows))
    counts = {}
    for _, s, _ in rows:
        counts[s] = counts.get(s, 0) + 1
    print(f"wrote {len(rows)} rows to {args.output}: {counts}")


if __name__ == "__main__":
    main()
