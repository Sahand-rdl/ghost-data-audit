"""One-time multimodal extraction: screenshots (PNG) and PDFs → JSON records cached in cache/vision/.

The model only transcribes visible facts into the same record shape the JSON parser already reads
(resource_id + fields); state, linkage and policy are still decided by engine.py.
"""
import base64
import csv
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MODEL = "claude-sonnet-5-5"
PROMPT = (Path(__file__).parent / "prompts" / "vision.md").read_text()
VISION_DIR = Path(__file__).parent / "cache" / "vision"


def _block(path):
    data = base64.b64encode(path.read_bytes()).decode()
    if path.suffix.lower() == ".pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}


def extract_one(llm, file_id, path, captured_at):
    out = VISION_DIR / f"{file_id}.json"
    content = [_block(path), {"type": "text", "text": f"Artifact {path.name}, captured {captured_at}. Extract the records."}]
    raw = llm.complete(MODEL, PROMPT, content, max_tokens=4000)
    data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    data["captured_at"] = captured_at
    data["source_file"] = path.name
    out.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    return file_id, len(data.get("records", []))


def ensure_extracted(llm, dataset_dir):
    """Extract every PNG/PDF listed in evidence_files.csv (response-cached, so reruns cost nothing)."""
    VISION_DIR.mkdir(parents=True, exist_ok=True)
    dataset_dir = Path(dataset_dir)
    jobs = [(r["file_id"], dataset_dir / r["file_path"], r["captured_at"])
            for r in csv.DictReader(open(dataset_dir / "evidence_files.csv"))
            if r["file_path"].lower().endswith((".png", ".pdf"))]

    def safe(job):
        try:
            return extract_one(llm, *job)
        except Exception as exc:  # a failed artifact is skipped, never fatal
            print(f"[vision] {job[0]} failed: {exc}")
            return job[0], -1

    with ThreadPoolExecutor(max_workers=5) as pool:
        return list(pool.map(safe, jobs))
