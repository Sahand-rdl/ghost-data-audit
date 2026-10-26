"""Participant-created evaluation cases (no API key needed).

Each case mutates a real sample request to probe one failure mode and checks the engine's behaviour.
Usage: python3 code/evaluation/custom_cases.py
"""
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
import intent  # noqa: E402
import main as app  # noqa: E402


def run():
    ds = app.ROOT / "dataset"
    auditor = app.build_auditor(ds)
    samples = {r["case_id"]: r for r in app.read_csv(ds / "sample_deletion_requests.csv")}
    results = []

    # 1. Decoy identity: a near-identical email (l.fontaine02 vs l.fontaine46) must not inherit case_03's records.
    decoy = dict(samples["case_03"], case_id="custom_01", email="l.fontaine02@yahoo.com")
    _, steps = auditor.audit(decoy)
    real = {s["resource_id"] for s in auditor.audit(samples["case_03"])[1]}
    leaked = real & {s["resource_id"] for s in steps}
    results.append(("custom_01 decoy email does not inherit another user's records", not leaked, f"leaked={sorted(leaked)}"))

    # 2. Time travel: auditing case_24 before any readback exists must not cite evidence captured later.
    early = dict(samples["case_24"], case_id="custom_02", audit_at="2026-09-01T00:00:00Z")
    _, steps = auditor.audit(early)
    late = [s for s in steps if s["evidence_id"] and auditor.file_captured[s["evidence_id"]] > early["audit_at"]]
    results.append(("custom_02 no evidence captured after audit_at is cited", not late, f"late={late[:2]}"))

    # 3. Non-deletion intent: an access request in Spanish with deletion-looking metadata is NOT_APPLICABLE.
    text = "Quisiera una copia de mis datos personales. No borren ni cambien nada, sigo usando la cuenta."
    llm_ok = None
    try:
        from llm import LLM
        llm_ok = intent.classify(text, LLM.from_env(app.ROOT))[0] is False
    except Exception:
        pass
    results.append(("custom_03 Spanish access request -> NOT_APPLICABLE (Haiku)", bool(llm_ok), f"llm_ok={llm_ok}"))

    # 4. Claims are not proof: case_09's account deletion is reported FAILED, but readback shows 404 -> ABSENT.
    _, steps = auditor.audit(samples["case_09"])
    acct = [s for s in steps if s["resource_id"] == "account_3960"]
    results.append(("custom_04 FAILED claim overridden by readback evidence", bool(acct) and acct[0]["operation"] == "VERIFY_RECORD_ABSENT", str(acct)))

    for name, passed, detail in results:
        print(f"{'PASS' if passed else 'FAIL'}  {name}  ({detail})")
    return results


if __name__ == "__main__":
    run()
