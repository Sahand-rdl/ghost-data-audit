# Evaluation Report — Ghost Data deletion-audit agent

Commands: `python3 code/evaluation/main.py --llm` (32 public samples vs `dataset/sample_output.csv`),
`--no-vision` (ablation), `python3 code/evaluation/custom_cases.py`, `python3 code/evaluation/validate_output.py`.

## Final metrics on the 32 sample requests

| Metric | Value | Definition |
|---|---|---|
| Case-level status accuracy | **100%** (32/32) | `deletion_status` equals gold |
| Row-level exact match | **62.5%** (20/32) | whole `steps_json` identical (every field, every position) |
| Step precision / recall / F1 | **95.8% / 94.3% / 0.950** | full step tuples (phase, system, resource, operation, state, evidence) |
| Field-level accuracy | **89.2%** | per field, steps aligned by position |
| Sequence accuracy | **100%** | matched steps appear in gold order |

Sequence is always correct by construction: `engine.build_steps` orders by phase, then the operation order of the
problem statement, then `system_id`, then `resource_id`. No model output influences order, IDs or status.

## Iterations: failures found → improvements made

| # | Failure found | Change | Status | Step F1 | Field |
|---|---|---|---|---|---|
| 1 | — | first end-to-end engine | 81.2% | 0.54 | 0.27 |
| 2 | most cases fell into the fallback row (typo `VERIFY_RECORD_ANONYMIZEED`) | fixed op mapping | 81.2% | 0.76 | 0.48 |
| 3 | readback traces use `rb-` ids, so `lookup_key=<email>` never joined its result line; 2 deletion texts missed | trace regex; intent keywords | 90.6% | 0.84 | 0.58 |
| 4 | accounts carry no identifier anywhere (only a deletion-worker submission) | global assignment of submissions to requests: window before `reported_at`, identifier-claimed accounts removed, unique candidates fixed iteratively | 90.6% | 0.84 | 0.72 |
| 5 | "absent from snapshot" overrode a failover replica that still held the row (replication drift, case_05) | omission-absence only when no direct observation; citations prefer files captured ≤ `audit_at` | 96.9% | 0.910 | 0.876 |
| 6 | Haiku: HTTP 400 (`temperature` deprecated on 5.x); 4 replies empty (thinking used the whole 60-token budget) | removed temperature, no retry on 4xx, budget 1024, empty replies never cached | 96.9% | 0.910 | 0.876 |
| 7 | 11 screenshots + 4 PDFs unread | `vision.py`: Sonnet transcribes records once → cached JSON, read by the same JSON parser | **100%** | 0.909 | 0.872 |
| 8 | 3 artifacts refer to records by alias (NST-2026-0718-1842, `user_17`, `delivery_confirmation_19.pdf`) | alias map from data-catalog activity rows | 100% | 0.909 | 0.872 |
| 9 | gold cites newest replica capture proving absence (case_01/02) | SQL replica tables register "full-copy" scopes | 100% | 0.919 | 0.874 |
| 10 | screenshot label "System: Account Platform" overrode `identity_service` → tombstone treated as DELETE | only known system ids may override | 100% | 0.932 | 0.898 |
| 11 | validator: case_61 `COMPLETE []` — catalog-confirmed attachment dropped by exposure filter | exposure filter applies only to timing-linked (weakest) records | 100% | **0.924** | **0.887** |

| 12 | linkage of identifier-less accounts ambiguous when several requests share a reporting window | soft constraint: the worker's reported result must match the workflow's claimed status (COMPLETE↔SUCCESS, PARTIALLY_COMPLETE↔PARTIAL, NOT_STARTED↔FAILED; claim-to-claim *linkage*, never proof of state); falls back when nothing matches (hand-crafted cases 06/08) | 100% | 0.948 | 0.883 |
| 13 | retained audit records read as absent: an unrelated `cache_lookup result=miss` line in the same trace was merged and treated as NOT_FOUND | infrastructure-noise events are not merged into a record; "miss" no longer means absent | 100% | **0.950** | **0.892** |

Step 11 lowers the sample score slightly (case_07 now also lists `object_19`) but fixes evaluation case_61,
whose only evidence is that catalog-confirmed attachment. We chose the general rule over fitting one sample.

## A/B tests and ablations

| Experiment | Variant A | Variant B | Decision |
|---|---|---|---|
| Intent: keyword rules vs `claude-haiku-5-5` | 550 requests (518 eval + 32 sample) | — | **0 disagreements**; Haiku primary (multilingual robustness), keywords as offline fallback and cross-check |
| Vision extraction | off: status 96.9%, F1 0.910 | on: status **100%**, F1 0.909→0.932 after fixes 8–10 | on; changes 8 eval cases built on image/PDF evidence (e.g. case_33 export in a PDF, case_63 marketing console) |
| Deletion-worker activity-window linkage | off: F1 0.914, field 0.858 | on: F1 0.910, field 0.876 | on (recall) + exposure filter for these weak links |
| Exposure filter scope | all non-account records: F1 0.932, but case_61 → `COMPLETE []` (contract error) | timing-linked only: F1 0.924, 0 errors | timing-linked only |
| Linkage of identifier-less records (2×2 grid) | after-account heuristic: F1 0.924 / exact 53.1%; + claim match: **0.948 / 59.4%** | request-window global assignment: 0.922 / 50.0%; + claim match: 0.937 / 50.0%; union of both: 0.940 / 56.2% | after-account + soft claim match |
| Determinism | run 1 (LLM) | run 2 (LLM), run 3 (`--no-llm`) | **byte-identical** output (same md5) |

## Custom evaluation cases (ours) — `code/evaluation/custom_cases.py`

| # | Case | Probes | Result |
|---|---|---|---|
| custom_01 | case_03 re-submitted as decoy `l.fontaine02@yahoo.com` | exact identity resolution; no record leakage between look-alike users | PASS |
| custom_02 | case_24 with `audit_at` moved to 2026-09-01 | time cutoff: nothing captured after `audit_at` cited | PASS |
| custom_03 | Spanish access request ("copia de mis datos… no borren nada") | non-deletion intent in another language → NOT_APPLICABLE | PASS |
| custom_04 | case_09: worker reported account deletion FAILED | claims are not proof; readback 404 → VERIFY_RECORD_ABSENT | PASS |

## Output contract validation (`validate_output.py`)

518 rows, sorted, exact header, valid JSON, consecutive steps, phase order, only allowed operation/state pairs,
COMPLETE = verification only, NOT_APPLICABLE ⇔ `[]`, every finding / COMPLETE verification cites a valid
`file_id`/`activity_id`/`audit_id`, future steps have empty `evidence_id`: **0 errors**.
Distribution: COMPLETE 161, INCOMPLETE 347, NOT_APPLICABLE 10.

**12 warnings (judgment call):** in 12 cases the only proof is a log/snapshot *entry* timestamped before
`audit_at` inside a file whose manifest export time is later. Gold samples use entry-level time (e.g. case_23 lists
`audit_record_4128`, which exists only inside a later-exported snapshot bundle), so we treat entry time as when
the fact became available and still cite the file. Files captured ≤ `audit_at` are always preferred.

## Known remaining gaps

- Anonymous analytics profiles (all identifiers null) anonymized *before* the account deletion in the worker batch
  are missed (cases 21, 25-28) or attributed to a neighbour (case_03 `analytics_5589`, case_20 `analytics_2265`).
  A request-window assignment was tried (iteration 12 grid) and rejected: it lowered precision more than it raised recall.

## Why exact match matters and why it is not 100%

The blind grader compares `steps_json` arrays to hidden answers; any extra, missing or mis-cited step breaks a
row's exact match, and position-based field scoring shifts every later step. Exact match is therefore the
strictest proxy we track. Remaining misses are 12 rows: 8 caused by identifier-less records (above), 3
hand-crafted cases (04: records with no linking evidence; 07/17: records the samples exclude), 1 account assignment.
- case_04: `account_004` / `analytics_901` have no identifier or activity linking them to the user (missed).
- Vision transcription is model-dependent; it is cached so runs are reproducible, and the cache can be regenerated.
