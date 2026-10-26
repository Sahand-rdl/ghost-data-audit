"""Score predictions against dataset/sample_output.csv.

Metrics: case status accuracy, exact steps match, step-level P/R/F1 (on full step tuples),
field-level accuracy (aligned by step position), and sequence accuracy (order of matched steps).
Usage: python3 code/evaluation/main.py [--verbose]
"""
import argparse
import json
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
import main as app  # noqa: E402

FIELDS = ["phase", "system_id", "resource_id", "operation", "state", "evidence_id"]


def tup(s):
    return tuple(s[f] for f in FIELDS)


def score(pred_rows, gold_rows, verbose=False):
    gold = {r["case_id"]: (r["deletion_status"], json.loads(r["steps_json"])) for r in gold_rows}
    m = dict(cases=0, status=0, exact=0, tp=0, fp=0, fn=0, field_hits=0, field_total=0, seq_ok=0)
    failures = []
    for case_id, status, steps in pred_rows:
        g_status, g_steps = gold[case_id]
        m["cases"] += 1
        m["status"] += status == g_status
        m["exact"] += [tup(s) for s in steps] == [tup(s) for s in g_steps]
        p, g = [tup(s) for s in steps], [tup(s) for s in g_steps]
        common = set(p) & set(g)
        m["tp"] += len(common)
        m["fp"] += len(set(p) - common)
        m["fn"] += len(set(g) - common)
        for i, gs in enumerate(g_steps):
            for f in FIELDS:
                m["field_total"] += 1
                m["field_hits"] += i < len(steps) and steps[i][f] == gs[f]
        m["seq_ok"] += [x for x in p if x in common] == [x for x in g if x in common]
        if p != g:
            failures.append((case_id, status, g_status, sorted(set(p) - common), sorted(set(g) - common)))
    prec = m["tp"] / max(1, m["tp"] + m["fp"])
    rec = m["tp"] / max(1, m["tp"] + m["fn"])
    res = {
        "cases": m["cases"], "status_accuracy": m["status"] / m["cases"], "exact_case_match": m["exact"] / m["cases"],
        "step_precision": prec, "step_recall": rec, "step_f1": 2 * prec * rec / max(1e-9, prec + rec),
        "field_accuracy": m["field_hits"] / max(1, m["field_total"]), "sequence_accuracy": m["seq_ok"] / m["cases"],
    }
    if verbose:
        for f in failures:
            print(f"\n{f[0]} pred={f[1]} gold={f[2]}\n  extra:  {f[3]}\n  missing:{f[4]}")
    return res, failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--llm", action="store_true")
    ap.add_argument("--no-vision", action="store_true", help="ablation: ignore cached screenshot/PDF extracts")
    args = ap.parse_args()
    ds = app.ROOT / "dataset"
    llm = None
    if args.llm:
        from llm import LLM
        llm = LLM.from_env(app.ROOT)
    auditor = app.build_auditor(ds, use_vision=not args.no_vision)
    rows = app.run(app.read_csv(ds / "sample_deletion_requests.csv"), auditor, llm)
    res, _ = score(rows, app.read_csv(ds / "sample_output.csv"), args.verbose)
    for k, v in res.items():
        print(f"{k:20s} {v:.3f}" if isinstance(v, float) else f"{k:20s} {v}")


if __name__ == "__main__":
    main()
