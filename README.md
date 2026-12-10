# Ghost Data Still Exists — deletion-audit agent

Audits whether a user's personal data was really deleted and writes `output.csv`
(`case_id,deletion_status,steps_json`) for every request in `dataset/deletion_requests.csv`. Built for the **HackerRank Orchestrate** hackathon (October 2026).

## 🥉 Hackathon Award

> **Bronze Medal Winner** — Ranked **#295 / 4,094** (**Top 8%**) of participants (awarded to the top 15%).

![HackerRank Orchestrate Certificate](./hackerrank-orchestrate-october26.gif)

## Run

```bash
# Python 3.9+, standard library only (no pip install needed)
echo "API_KEY=<your Anthropic key>" > .env      # or export API_KEY=...
python3 code/main.py                            # full run → ./output.csv + code/evaluation/usage_report.md
python3 code/main.py --no-llm                   # fully offline (keyword intent fallback)
python3 code/evaluation/main.py --llm           # score on the 32 public samples
python3 code/evaluation/custom_cases.py         # our extra evaluation cases
python3 code/evaluation/validate_output.py      # submission contract checks on output.csv
```

## Architecture — "the model classifies, code decides"

```
vision.py    once per artifact: claude-sonnet-5-5 transcribes screenshots/PDFs into JSON records (cached)
request ──► intent.py (claude-haiku-5-5, keyword fallback) ──► NOT_APPLICABLE → []
                │ deletion authorized
                ▼
evidence.py  every JSON / log (5 layouts) / SQLite snapshot / handover text / vision extract → one observation table
             (file_id, observed_at, system, resource_id, identifiers, present, PII, enabled, restore_allowed)
engine.py    1. identity: current + historical emails (user_audit_log) + sha256 email hashes + user_id
             2. linkage: identifiers in evidence, data-catalog links, deletion-worker activity windows,
                global account assignment for accounts with no identifier anywhere
             3. state at audit_at: newest observation ≤ audit_at (workflow results are claims, never proof)
             4. policy: deletion_rules.csv per category (DELETE / REDACT / ANONYMIZE / RETAIN / tombstone,
                data flows → DISABLE, restorable backups → BLOCK_RESTORE)
             5. steps: findings → remediation → verification, ordered by operation table, system_id, resource_id
main.py      orchestration, per-case try/except fallback (never drops a row), exact-schema CSV writer
llm.py       stdlib Anthropic client: sha256 disk cache, retry/backoff, token + cost accounting → usage_report.md
prompts/     intent.md, vision.md (prompts kept in Markdown so they are reviewable)
```

Why hybrid: decisions must be reproducible, ordered and grounded in real IDs. LLMs never emit IDs or statuses,
so they cannot hallucinate evidence. Cost for the full run: ≈ $0.64 (see `code/evaluation/usage_report.md`).
Reproducibility: responses are cached by request hash, so reruns are byte-identical (verified: 3 runs, same md5).

Results on the public samples: status 100%, exact row match 62.5%, step F1 0.950, field 0.892, sequence 100%
(details and failure analysis: `code/evaluation/evaluation_report.md`).

## Design decisions, experiments and why we took each turn

Full metrics and per-iteration tables: `code/evaluation/evaluation_report.md`. Token/cost: `code/evaluation/usage_report.md`.

### Starting strategy (planned before coding, from our June/August hackathons and the winning solutions)
- **Model describes / classifies, code decides.** In June the LLM wrote verdicts and invented image IDs; in August it
  invented evidence IDs. Here the LLM never emits a status, an ID, or an order: statuses and steps come from
  deterministic, testable code, so they are reproducible and grounded in participant-visible evidence.
- **Never drop a row** (per-case fallback), **exact-schema writer**, **disk cache + token/cost accounting**, honest
  evaluation with failures listed — all lessons from previous code-zip scores.
- **Hybrid model use:** `claude-haiku-5-5` for request intent (multilingual), `claude-sonnet-5-5` only where text
  parsing cannot reach (screenshots/PDFs). Planned Sonnet "adjudication" of low-confidence cases was never needed.

### What differs from the initial plan, and why
| Planned | Final | Reason |
|---|---|---|
| Anthropic SDK | stdlib `urllib` client (`code/llm.py`) | SDK not installed; zero dependencies is more reproducible |
| Sonnet adjudicates uncertain cases | Sonnet only transcribes 15 images/PDFs once | decisions never needed a model; multimodal evidence was the real gap (status 96.9% → 100%) |
| Link evidence by identifiers | identifiers + email hashes + data-catalog aliases + deletion-worker timing + claim-matched account assignment | some accounts/analytics carry no identifier anywhere in the evidence |
| "Newest observation wins" | newest *direct* observation wins; "absent from snapshot" only when nothing observes the record | a replica still holding a record means it is not deleted (replication drift) |
| Validation as a final checklist | `validate_output.py` run every iteration | it caught a contract error (case_61 `COMPLETE []`) after we believed the output was clean |

### Experiments, including the ones we rejected (32 public samples)
| Experiment | Result | Decision |
|---|---|---|
| Intent: keyword rules vs Haiku | 0 / 550 disagreements | Haiku primary, keywords as offline fallback and cross-check |
| Vision extraction off vs on | status 96.9% → 100% | kept |
| Deletion-worker timing linkage off vs on | F1 0.914 vs 0.910, field 0.858 vs 0.876 | kept (recall) |
| Exposure filter on all records vs timing-linked only | F1 0.932 but case_61 broke vs F1 0.924, 0 errors | timing-linked only — general rule over fitting one sample |
| Linkage grid: after-account vs request-window, ± claim matching, union | after-account + claim match best (F1 0.948, exact 59.4%); request-window 0.922–0.937; union 0.940 | **rejected** request-window and union |
| Claim matching hard vs soft | hard dropped hand-crafted cases 06/08 accounts | soft (falls back when nothing matches) |
| Determinism: 2 LLM runs + 1 `--no-llm` run | byte-identical (same md5) | responses cached by request hash |

### Failures we hit and how they were fixed (chronological)
1. Typo in a verify operation sent most cases to the fallback row → fixed; status 81% → 81%, F1 0.54 → 0.76.
2. Readback logs use `rb-` trace ids, so lookup keys never joined result lines → regex fix (status → 90.6%).
3. Accounts with no identifier anywhere → global assignment of deletion-worker submissions to requests.
4. Snapshot "absence" overrode a replica that still had the record → absence only without direct observation (96.9%).
5. Haiku HTTP 400 (`temperature` deprecated on 5.x) and empty replies (thinking consumed a 60-token budget) →
   removed temperature, budget 1024, empty replies never cached.
6. Screenshot label "System: Account Platform" overrode `identity_service` → only known system ids accepted.
7. A `cache_lookup result=miss` log line in the same trace marked retained audit records absent → infrastructure
   noise events excluded (exact match 59.4% → 62.5%).

### Deliberately not done (to avoid overfitting the 32 samples)
- Pairing identifier-less analytics profiles to requests inside a shared deletion batch: the evidence carries no
  distinguishing signal (order differs per record type, all identifiers null); a pairing rule would be a guess.
- Special-casing hand-crafted samples 04/07/17 (e.g. dropping catalog-confirmed records the samples omit).
- Citations whose log/snapshot *entry* precedes `audit_at` inside a later-exported file (12 cases) are kept, matching
  the samples' own behaviour; the validator reports them as warnings.

### Final results (samples)
Status 100% · exact row match 62.5% · step F1 0.950 · field 0.892 · sequence 100% · 4/4 custom cases ·
518-row output with 0 contract errors · full run ≈ $0.64 (≈ $0.0012 per request).
