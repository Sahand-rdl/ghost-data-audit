"""Evidence parsers: normalize every evidence file into a flat list of observations.

An observation is one statement "at time t, file f saw resource r in this shape".
All formats (JSON exports, logs in several layouts, SQLite snapshots, handover text,
cached vision extracts) collapse into the same dict so the engine stays format-agnostic.
"""
import csv
import json
import re
import sqlite3
from pathlib import Path

PREFIX_SYSTEM = [
    ("data_flow_", "integration_service"), ("audit_record_", "security_service"),
    ("account_", "account_service"), ("search_", "search_service"),
    ("analytics_", "analytics_platform"), ("support_", "support_platform"),
    ("export_", "export_service"), ("backup_", "backup_service"),
    ("tombstone_", "identity_service"), ("marketing_", "marketing_platform"),
    ("object_", "object_storage"),
]
KNOWN_SYSTEMS = {system for _, system in PREFIX_SYSTEM}
RID_RE = re.compile(r"\b(?:data_flow|audit_record|account|search|analytics|support|export|backup|tombstone|marketing|object)_\d+\b")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HASH_RE = re.compile(r"\b[0-9a-f]{64}\b")
USER_RE = re.compile(r"\buser_\d+\b")
KV_RE = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')
TS_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")
TRACE_RE = re.compile(r"\b(?:tr|rb)-[\w-]+")
NULLS = {None, "", "null", "None", "NULL"}
# Fields that directly identify a person (customer_reference/user_id are stable refs, handled separately).
DIRECT_FIELDS = {"email", "phone", "full_name", "name", "display_name", "email_hash", "requester_name",
                 "requester_email", "requester_phone", "owner_email", "owner_phone", "customer_email",
                 "matched_value", "correlation_key"}
REF_FIELDS = {"customer_reference", "user_id", "subject_reference"}


def system_of(rid):
    for prefix, system in PREFIX_SYSTEM:
        if rid.startswith(prefix):
            return system
    return None


def identifiers_in(text):
    text = str(text)
    found = {e.lower() for e in EMAIL_RE.findall(text)}
    found |= set(HASH_RE.findall(text))
    found |= set(USER_RE.findall(text))
    return found


def _truthy(v):
    return str(v).strip().lower() in {"1", "true", "yes", "active", "enabled"}


def make_obs(file_id, t, rid, fields, present=True, status=None):
    """Build one observation from a flat field dict."""
    fields = {k: v for k, v in fields.items() if k != "resource_id"}
    direct = {k: v for k, v in fields.items() if k in DIRECT_FIELDS and v not in NULLS}
    refs = {k: v for k, v in fields.items() if k in REF_FIELDS and v not in NULLS}
    obs = {
        "file_id": file_id, "t": t, "rid": rid, "system": system_of(rid),
        "present": present, "status": status, "fields": fields,
        "direct_pii": bool(direct), "has_ref": bool(refs),
        "ids": identifiers_in(json.dumps(fields, default=str)),
    }
    for key in ("enabled",):
        if key in fields and fields[key] not in NULLS:
            obs["enabled"] = _truthy(fields[key])
    for key in ("restore_allowed", "eligible"):
        if key in fields and fields[key] not in NULLS:
            obs["restore_allowed"] = _truthy(fields[key])
    if "download_available" in fields and not _truthy(fields["download_available"]):
        obs["present"] = False
    code = str(fields.get("status_code") or fields.get("http_status") or "")
    if code == "404" or str(fields.get("rows")) == "0" or str(fields.get("result")).upper() == "NOT_FOUND":
        obs["present"] = False
    return obs


def _flatten(d):
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            for k2, v2 in _flatten(v).items():
                out.setdefault(k2, v2)
        elif isinstance(v, list):
            continue
        else:
            out[k] = v
    return out


STATUS_WORDS = {"FOUND": True, "NOT_FOUND": False, "IDENTIFIABLE": True, "ANONYMIZED": True,
                "ACTIVE": True, "BLOCKED": True, "DISABLED": True, "REDACTED": True, "DELETED": False}


ALIASES = {}  # printed reference -> resource_id, filled from data-catalog LINK_RESOURCE_IDENTITY activity


def parse_json(file_id, path, captured_at):
    data = json.loads(path.read_text())
    obs, scopes = [], []

    def walk(node, t):
        if isinstance(node, dict):
            t = node.get("observed_at") or node.get("recorded_at") or node.get("captured_at") or t
            if "data_store" in node and isinstance(node.get("records"), list):
                scopes.append((node["data_store"], t, {r.get("resource_id") for r in node["records"] if isinstance(r, dict)}))
            rid = node.get("resource_id")
            if isinstance(rid, str) and not system_of(rid):
                # A transcribed record may be keyed by any printed reference; resolve it through the
                # data-catalog aliases using the key or any field value (e.g. a statement number).
                values = [rid] + [v for v in _flatten(node).values() if isinstance(v, str)]
                alias = next((v for v in values if v in ALIASES), None)
                if alias:
                    node = dict(node, resource_id=ALIASES[alias], printed_reference=alias)
                    rid = ALIASES[alias]
            if isinstance(rid, str) and system_of(rid):
                fields = _flatten(node)
                status = str(fields.get("result") or "").upper() or None
                o = make_obs(file_id, t, rid, fields, status=status)
                if fields.get("system") in KNOWN_SYSTEMS and fields.get("system") != o["system"]:
                    o["system"] = fields["system"]
                obs.append(o)
                return
            for v in node.values():
                walk(v, t)
        elif isinstance(node, list):
            for v in node:
                walk(v, t)

    walk(data, data.get("exported_at") or data.get("captured_at") or captured_at)
    return obs, scopes


def parse_sql(file_id, path, captured_at):
    con = sqlite3.connect(":memory:")
    con.executescript(path.read_text())
    obs, scopes = [], []
    scope_times = {}
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
    if "snapshot_scope" in tables:
        scope_times = dict(con.execute("select origin_system, captured_at from snapshot_scope"))
    for table in tables:
        if table == "snapshot_scope":
            continue
        cur = con.execute(f'select * from "{table}"')
        cols = [c[0] for c in cur.description]
        if "resource_id" not in cols:
            continue
        seen = set()
        for row in cur.fetchall():
            rec = dict(zip(cols, row))
            for blob_key in ("payload", "record_json", "data", "document"):
                if isinstance(rec.get(blob_key), str) and rec[blob_key].startswith("{"):
                    rec.update(_flatten(json.loads(rec.pop(blob_key))))
            for k, v in list(rec.items()):
                if isinstance(v, str) and v.startswith("{") and k not in ("resource_id",):
                    try:
                        rec.update(_flatten(json.loads(v)))
                    except ValueError:
                        pass
            rid = rec["resource_id"]
            seen.add(rid)
            sysname = system_of(rid)
            t = scope_times.get(sysname) or captured_at
            o = make_obs(file_id, t, rid, rec)
            o["table"] = table
            obs.append(o)
        if not scope_times and seen:
            # Replica capture without a scope table: each table is one full copy of its system.
            for sysname in {system_of(r) for r in seen}:
                scopes.append((sysname, captured_at, {r for r in seen if system_of(r) == sysname}))
    for sysname, t in scope_times.items():
        rids = {o["rid"] for o in obs if o["system"] == sysname}
        scopes.append((sysname, t, rids))
    return obs, scopes


def _log_fields(line):
    clean = line.replace('\\"', '"')
    fields = {}
    m = re.search(r"\{.*\}", clean)
    if m:
        try:
            fields.update(json.loads(m.group(0)))
        except ValueError:
            pass
    for k, v in KV_RE.findall(clean):
        fields.setdefault(k, v.strip('"'))
    if "event" not in fields:
        m = re.search(r"\] (\w+):|\| (\w+) \| instance", clean)
        if m:
            fields["event"] = m.group(1) or m.group(2)
    return fields


def parse_log(file_id, path, captured_at):
    """Group log lines by trace id so a lookup_key on a *_started line links to the *_completed result."""
    obs, traces = [], {}
    for line in path.read_text().splitlines():
        ts = TS_RE.match(line)
        if not ts:
            continue
        fields = _log_fields(line)
        trace = TRACE_RE.search(line)
        key = trace.group(0) if trace else f"line-{len(traces)}"
        group = traces.setdefault(key, {"t": ts.group(1), "fields": {}, "rids": set(), "events": set()})
        group["t"] = ts.group(1)
        if fields.get("event"):
            group["events"].add(str(fields["event"]))
        if str(fields.get("event")) in NOISE_EVENTS:
            continue  # infrastructure chatter in the same trace (e.g. cache miss) says nothing about the record
        for k, v in fields.items():
            if k not in group["fields"] or group["fields"][k] in NULLS:
                group["fields"][k] = v
        rid = fields.get("resource_id")
        if rid and system_of(rid):
            group["rids"].add(rid)
    for group in traces.values():
        for rid in group["rids"]:
            o = make_obs(file_id, group["t"], rid, group["fields"])
            o["events"] = group["events"]
            if "message_pii_scan" in group["events"]:
                o["pii_scan"] = True
            obs.append(o)
    return obs, []


NOISE_EVENTS = {"cache_lookup", "connection_acquired", "dependency_retry", "consumer_lag", "flag_snapshot_loaded"}
HANDOVER_RE = re.compile(r"- (\S+) \| (\w+) \| (\S+) \| (\w+) \| (\w+) \| (.+)$")


def parse_handover(file_id, path, captured_at):
    obs = []
    for line in path.read_text().splitlines():
        m = HANDOVER_RE.match(line.strip())
        if not m:
            continue
        t, system, rid, category, status, subject = m.groups()
        fields = {"record_type": category, "result": status, "subject_reference": subject}
        o = make_obs(file_id, t, rid, fields, present=STATUS_WORDS.get(status, True), status=status)
        o["system"] = system
        o["direct_pii"] = status in {"FOUND", "IDENTIFIABLE"} and "@" in subject
        if category == "DATA_FLOW":
            o["enabled"] = status == "ACTIVE"
        if category == "BACKUP_ARCHIVE":
            o["restore_allowed"] = status == "ACTIVE"
        obs.append(o)
    return obs, []


def load_aliases(dataset_dir):
    """Data catalog rows say e.g. 'linked export_1842 (NST-2026-0718-1842) to ...': map the alias to the id."""
    for row in csv.DictReader(open(Path(dataset_dir) / "system_activity.csv")):
        if row["event_type"] == "LINK_RESOURCE_IDENTITY":
            m = re.search(r"(?:linked|confirmed) (\S+) \(([^)]+)\)", row["details"])
            if m and m.group(1) != m.group(2):
                ALIASES[m.group(2)] = m.group(1)


def load_evidence(dataset_dir, vision_dir=None):
    """Return (observations, scopes, manifest) for every file in evidence_files.csv."""
    dataset_dir = Path(dataset_dir)
    load_aliases(dataset_dir)
    manifest = {r["file_id"]: r for r in csv.DictReader(open(dataset_dir / "evidence_files.csv"))}
    all_obs, all_scopes = [], []
    for file_id, row in manifest.items():
        path = dataset_dir / row["file_path"]
        captured = row["captured_at"]
        suffix = path.suffix.lower()
        try:
            if suffix == ".json":
                obs, scopes = parse_json(file_id, path, captured)
            elif suffix == ".sql":
                obs, scopes = parse_sql(file_id, path, captured)
            elif suffix == ".log":
                obs, scopes = parse_log(file_id, path, captured)
            elif suffix == ".txt":
                obs, scopes = parse_handover(file_id, path, captured)
            elif vision_dir and (Path(vision_dir) / f"{file_id}.json").exists():
                obs, scopes = parse_json(file_id, Path(vision_dir) / f"{file_id}.json", captured)
            else:
                obs, scopes = [], []
        except Exception as exc:  # one bad file must not sink the run
            print(f"[evidence] failed to parse {file_id} {path.name}: {exc}")
            obs, scopes = [], []
        for o in obs:
            o["captured_at"] = captured
            if not o["t"]:
                o["t"] = captured
        all_obs.extend(obs)
        all_scopes.extend((file_id, s, t, rids) for s, t, rids in scopes)
    return all_obs, all_scopes, manifest
