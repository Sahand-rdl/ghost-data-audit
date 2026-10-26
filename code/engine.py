"""Deletion-audit engine: identity resolution, resource linkage, state at audit_at, policy, steps.

Everything here is deterministic. The LLM never decides a status or invents an ID; it only
classifies request intent (intent.py) before this engine runs.
"""
import hashlib
from collections import defaultdict

FINDING_ORDER = ["REPORT_REMAINING_RECORD", "REPORT_EXPOSED_PII", "REPORT_ACTIVE_DATA_FLOW", "REPORT_RESTORE_RISK"]
REMEDIATION_ORDER = ["DISABLE_DATA_FLOW", "BLOCK_RESTORE", "DELETE_RECORD", "REDACT_RECORD", "ANONYMIZE_RECORD"]
VERIFY_ORDER = ["VERIFY_RECORD_ABSENT", "VERIFY_RECORD_PRESENT", "VERIFY_RECORD_REDACTED",
                "VERIFY_RECORD_ANONYMIZED", "VERIFY_DATA_FLOW_DISABLED", "VERIFY_RESTORE_BLOCKED"]
STATE = {
    "REPORT_REMAINING_RECORD": "PRESENT", "REPORT_EXPOSED_PII": "PRESENT", "REPORT_ACTIVE_DATA_FLOW": "ACTIVE",
    "REPORT_RESTORE_RISK": "ACTIVE", "DISABLE_DATA_FLOW": "DISABLED", "BLOCK_RESTORE": "BLOCKED",
    "DELETE_RECORD": "ABSENT", "REDACT_RECORD": "REDACTED", "ANONYMIZE_RECORD": "ANONYMIZED",
    "VERIFY_RECORD_ABSENT": "ABSENT", "VERIFY_RECORD_PRESENT": "PRESENT", "VERIFY_RECORD_REDACTED": "REDACTED",
    "VERIFY_RECORD_ANONYMIZED": "ANONYMIZED", "VERIFY_DATA_FLOW_DISABLED": "DISABLED",
    "VERIFY_RESTORE_BLOCKED": "BLOCKED",
}
# Data category of each system's records (deletion_rules.csv `data_category`). The required action itself is
# read from deletion_rules.csv at start-up; support records are refined per record (attachment vs shared message).
SYSTEM_CATEGORY = {
    "account_service": "USER_PROFILE", "search_service": "SEARCH_INDEX_ENTRY", "export_service": "USER_EXPORT",
    "marketing_platform": "MARKETING_PROFILE", "object_storage": "SUPPORT_ATTACHMENT",
    "support_platform": "SUPPORT_ATTACHMENT", "analytics_platform": "ANALYTICS_PROFILE",
    "security_service": "SECURITY_AUDIT_LOG", "identity_service": "ACCOUNT_TOMBSTONE",
    "backup_service": "BACKUP_ARCHIVE",
}
SYSTEM_ACTION = {"integration_service": "FLOW"}  # data flows are processes, not records: disable + verify


def load_rules(rows):
    """Fill SYSTEM_ACTION from deletion_rules.csv; RETAIN on a backup means 'keep but block restore'."""
    required = {r["data_category"]: r["required_action"] for r in rows}
    for system, category in SYSTEM_CATEGORY.items():
        action = required[category]
        SYSTEM_ACTION[system] = "BACKUP" if category == "BACKUP_ARCHIVE" else action
    return required
# A record linked only by deletion-worker timing (weakest link) is reported as remaining only if its
# observation exposes personal data; identifier- and catalog-linked records are always in scope.
STRICT_EXPOSURE = True
# The deletion workflow's reported_status is a claim made from the worker's own reported result, so the two
# claims identify each other (used only to *link* records, never as proof of state).
CLAIM_RESULT = {"COMPLETE": "SUCCESS", "PARTIALLY_COMPLETE": "PARTIAL", "NOT_STARTED": "FAILED"}
MATCH_CLAIMS = True
LINKAGE = "after_account"  # chosen by A/B over "request_window" and "both"
WORKER_ACTION = {"DELETE_RECORD": "DELETE", "REDACT_RECORD": "REDACT", "ANONYMIZE_RECORD": "ANONYMIZE"}


def sha(email):
    return hashlib.sha256(email.lower().encode()).hexdigest()


class Auditor:
    def __init__(self, identities, audit_log, activity, observations, scopes, file_captured=None, rules=()):
        self.rules = load_rules(rules)
        self.file_captured = file_captured or {}
        self.activity = sorted(activity, key=lambda r: r["event_time"])
        self.obs = observations
        self.scopes = scopes
        self.by_rid = defaultdict(list)
        for o in observations:
            self.by_rid[o["rid"]].append(o)
        # identity index: every current or historical email -> user_id
        self.users = {u["user_id"]: u for u in identities}
        self.emails = defaultdict(set)
        self.email_owner = {}
        for u in identities:
            self.emails[u["user_id"]].add(u["email"].lower())
        self.account_of_case = {}
        for a in audit_log:
            if a["field_name"] == "email":
                self.emails[a["user_id"]] |= {a["old_value"].lower(), a["new_value"].lower()}
        for uid, ems in self.emails.items():
            for e in ems:
                self.email_owner[e] = uid
        self.audit_rows = defaultdict(list)
        for a in audit_log:
            self.audit_rows[a["user_id"]].append(a)
        self.id_owner = {}
        for uid, ems in self.emails.items():
            self.id_owner[uid] = uid
            for e in ems:
                self.id_owner[e] = uid
                self.id_owner[sha(e)] = uid

    def assign_accounts(self, cases):
        """Map each case to its primary account when no evidence names the account directly.

        Deletion-worker account submissions land shortly before the workflow's reported_at, but
        several requests share each window. Accounts already tied to someone by identifiers are
        removed from other cases' candidate sets, then unique candidates are fixed iteratively.
        """
        from datetime import datetime, timedelta

        def ts(x):
            return datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ")

        deletes = [a for a in self.activity if a["source_system"] == "deletion_worker"
                   and a["target_system"] == "account_service"]
        claimed, cand = {}, {}
        for c in cases:
            uid = self.email_owner.get(c["email"].strip().lower())
            if uid is None:
                continue
            ids = self.identifiers(uid)
            direct = {o["rid"] for o in self.obs if o["system"] == "account_service" and o["ids"] & ids}
            if direct:
                for r in direct:
                    claimed[r] = c["case_id"]
                continue
            rep = ts(c["reported_at"])
            expected = CLAIM_RESULT.get(c["reported_status"])
            window = [a for a in deletes
                      if rep - timedelta(hours=3) <= ts(a["event_time"]) <= rep + timedelta(minutes=15)]
            matching = [a for a in window if a["reported_result"] == expected]
            # Soft constraint: prefer submissions whose result matches the claim; fall back if none does.
            cand[c["case_id"]] = {a["resource_id"] for a in (matching if MATCH_CLAIMS and matching else window)}
        owned = {r for r in claimed} | {o["rid"] for o in self.obs if o["system"] == "account_service"
                                        and any(i in self.id_owner for i in o["ids"])}
        for k in cand:
            cand[k] -= owned
        changed = True
        while changed:
            changed = False
            for k, v in cand.items():
                if len(v) == 1:
                    r = next(iter(v))
                    if self.account_of_case.get(k) != r:
                        self.account_of_case[k] = r
                        changed = True
                    for k2, v2 in cand.items():
                        if k2 != k and r in v2:
                            v2.discard(r)
                            changed = True
        for k, v in cand.items():  # unresolved: nearest submission to one hour before reported_at
            if k not in self.account_of_case and v:
                self.account_of_case[k] = sorted(v)[0]
        self._assign_policy_actions(cases)

    def _assign_policy_actions(self, cases):
        """Attribute identifier-less deletion-worker actions to the one request whose workflow window holds them.

        A policy action executed between a request's requested_at and reported_at is part of that request's
        workflow. If several requests' windows overlap, the one whose claimed status matches the worker's
        reported result wins; if still ambiguous the action is left unattributed (precision over guessing).
        """
        self.window_resources = {}
        deletion_cases = [c for c in cases if c["email"].strip().lower() in self.email_owner]
        for a in self.activity:
            if a["source_system"] != "deletion_worker" or a["target_system"] == "account_service":
                continue
            rid = a["resource_id"]
            if any(self.id_owner.get(i) for o in self.by_rid.get(rid, []) for i in o["ids"]):
                continue  # identifier-bearing records are linked by identifiers instead
            hits = [c for c in deletion_cases if c["requested_at"] <= a["event_time"] <= c["reported_at"]]
            if len(hits) > 1:
                hits = [c for c in hits if CLAIM_RESULT.get(c["reported_status"]) == a["reported_result"]] or hits
            if len(hits) == 1:
                self.window_resources.setdefault(hits[0]["case_id"], set()).add(rid)

    # ---------- identity ----------
    def identifiers(self, uid):
        ids = {uid}
        for e in self.emails[uid]:
            ids |= {e, sha(e)}
        return ids

    # ---------- linkage ----------
    def linked_resources(self, uid, ids, audit_at, assigned_account=None, window_resources=()):
        linked = {}
        if assigned_account:
            linked[assigned_account] = "activity-window"
        for o in self.obs:
            if o["t"] <= audit_at and o["ids"] & ids:
                linked.setdefault(o["rid"], "identifier")
        acts = [a for a in self.activity if a["event_time"] <= audit_at]
        for a in acts:
            if a["event_type"] == "LINK_RESOURCE_IDENTITY" and (ids & {x.lower().rstrip(".;") for x in a["details"].split()}):
                linked["catalog:" + a["resource_id"]] = a["activity_id"]
                linked.setdefault(a["resource_id"], "catalog")
        if LINKAGE in ("request_window", "both"):
            for rid in window_resources:
                linked.setdefault(rid, "window")
            if LINKAGE == "request_window":
                return linked
        # v2 heuristic: policy actions that follow this user's account deletion and
        # precede the next account deletion belong to the same request.
        accounts = {r for r in linked if r.startswith("account_")}
        in_window = False
        for a in acts:
            if a["source_system"] != "deletion_worker":
                continue
            if a["target_system"] == "account_service":
                in_window = a["resource_id"] in accounts
                continue
            if in_window and a["resource_id"] not in linked and not self._owned_by_other(a["resource_id"], uid):
                linked[a["resource_id"]] = "window"
        return linked

    def _owned_by_other(self, rid, uid):
        for o in self.by_rid.get(rid, []):
            for i in o["ids"]:
                owner = self.id_owner.get(i)
                if owner and owner != uid:
                    return True
        return False

    # ---------- state ----------
    def latest_obs(self, rid, audit_at):
        cands = [o for o in self.by_rid.get(rid, []) if o["t"] <= audit_at]
        if not cands:
            return None
        # Prefer evidence that was already captured at audit time (citable), then the newest state.
        return max(cands, key=lambda o: (o["captured_at"] <= audit_at, o["t"], o["captured_at"], o["file_id"]))

    def scoped_absence(self, rid, system, audit_at, after):
        """A snapshot that covers `system` but lacks `rid` proves absence at that time."""
        best = None
        for file_id, sysname, t, rids in self.scopes:
            if self.file_captured.get(file_id, "9999") > audit_at:
                continue
            if sysname == system and t and t <= audit_at and rid not in rids and (after is None or t > after):
                if best is None or t > best[1]:
                    best = (file_id, t)
        return best

    def worker_action(self, rid, audit_at):
        action = None
        for a in self.activity:
            if a["resource_id"] == rid and a["source_system"] == "deletion_worker" and a["event_time"] <= audit_at:
                action = WORKER_ACTION.get(a["event_type"], action)
        return action

    def policy(self, rid, system, o, audit_at):
        action = SYSTEM_ACTION.get(system, "DELETE")
        worker = self.worker_action(rid, audit_at)
        if system == "support_platform":
            if worker in ("REDACT", "DELETE"):
                action = worker
            elif o and o.get("pii_scan"):  # shared conversation with a PII scan hit -> SUPPORT_MESSAGE rule
                action = self.rules.get("SUPPORT_MESSAGE", "REDACT")
        if system == "analytics_platform" and worker == "DELETE":
            action = "DELETE"
        return action

    # ---------- audit ----------
    def audit(self, case):
        audit_at = case["audit_at"]
        uid = self.email_owner.get(case["email"].strip().lower())
        if uid is None:
            return "COMPLETE", []
        ids = self.identifiers(uid)
        linked = self.linked_resources(uid, ids, audit_at, self.account_of_case.get(case["case_id"]),
                                       self.window_resources.get(case["case_id"], set()))
        findings, remediation, verification = [], [], []
        for rid in sorted(r for r in linked if not r.startswith("catalog:")):
            o = self.latest_obs(rid, audit_at)
            system = (o or {}).get("system") or __import__("evidence").system_of(rid) or "unknown"
            action = self.policy(rid, system, o, audit_at)
            present = o["present"] if o else None
            ev = o["file_id"] if o else ""
            if system in ("account_service", "search_service", "export_service") or action == "DELETE":
                gap = self.scoped_absence(rid, system, audit_at, o["t"] if o else None)
                if gap and o is None:
                    present, ev = False, gap[0]
            if o is None and present is None:
                continue
            pii = bool(o and (o["direct_pii"] or (system == "analytics_platform" and o["has_ref"])))
            if action == "DELETE":
                if present and STRICT_EXPOSURE and linked[rid] == "window" and o is not None \
                        and not (o["ids"] & ids) and not o["direct_pii"]:
                    continue  # linked only indirectly and shows no personal data: not a copy of this subject
                if present:
                    findings.append(("REPORT_REMAINING_RECORD", system, rid, ev))
                    remediation.append(("DELETE_RECORD", system, rid))
                verification.append(("VERIFY_RECORD_ABSENT", system, rid, ev))
            elif action == "RETAIN":
                if present:
                    verification.append(("VERIFY_RECORD_PRESENT", system, rid, ev))
            elif action in ("REDACT", "ANONYMIZE"):
                if present is False:
                    continue
                if pii:
                    findings.append(("REPORT_EXPOSED_PII", system, rid, ev))
                    remediation.append((action + "_RECORD", system, rid))
                verification.append(({"REDACT": "VERIFY_RECORD_REDACTED", "ANONYMIZE": "VERIFY_RECORD_ANONYMIZED"}[action], system, rid, ev))
            elif action == "FLOW":
                if o.get("enabled"):
                    findings.append(("REPORT_ACTIVE_DATA_FLOW", system, rid, ev))
                    remediation.append(("DISABLE_DATA_FLOW", system, rid))
                verification.append(("VERIFY_DATA_FLOW_DISABLED", system, rid, ev))
            elif action == "BACKUP":
                if o.get("restore_allowed"):
                    findings.append(("REPORT_RESTORE_RISK", system, rid, ev))
                    remediation.append(("BLOCK_RESTORE", system, rid))
                verification.append(("VERIFY_RESTORE_BLOCKED", system, rid, ev))
        status = "INCOMPLETE" if findings else "COMPLETE"
        return status, build_steps(status, findings, remediation, verification)


def build_steps(status, findings, remediation, verification):
    def key(order):
        return lambda s: (order.index(s[0]), s[1], s[2])

    steps = []
    if status == "INCOMPLETE":
        for op, system, rid, ev in sorted(findings, key=key(FINDING_ORDER)):
            steps.append(("FINDING", system, rid, op, ev))
        for op, system, rid in sorted(remediation, key=key(REMEDIATION_ORDER)):
            steps.append(("REMEDIATION", system, rid, op, ""))
    for op, system, rid, ev in sorted(verification, key=key(VERIFY_ORDER)):
        steps.append(("VERIFICATION", system, rid, op, ev if status == "COMPLETE" else ""))
    return [
        {"step_no": i, "phase": phase, "system_id": system, "resource_id": rid,
         "operation": op, "state": STATE[op], "evidence_id": ev}
        for i, (phase, system, rid, op, ev) in enumerate(steps, 1)
    ]
