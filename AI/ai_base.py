# ai_base.py
import csv
import json
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from scrapegraphai.graphs import SmartScraperGraph

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=BASE_DIR / ".env", override=True, encoding="utf-8")

api_key = os.getenv("OPENAI_API_KEY")
if not api_key:
    raise ValueError("OPENAI_API_KEY not found in .env")

GRAPH_CONFIG = {
    "llm": {"api_key": api_key, "model": "openai/gpt-4o-mini"},
    "verbose": False,
    "headless": True,
}

CSV_HEADERS = [
    "engine", "block", "flight_no", "flight_type",
    "launch_date", "launch_pad", "landing",
    "turnaround", "status", "total_launches",
]

def load_csv_filtered(path=None, filter_fn=None):
    if path is None:
        path = Path(__file__).resolve().parent.parent / "blocks.csv"
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, fieldnames=CSV_HEADERS)
        for row in reader:
            if filter_fn is None or filter_fn(row):
                rows.append(",".join(row[h] for h in CSV_HEADERS))
    return "\n".join(rows)

def load_csv(path=None):
    if path is None:
        # Always find blocks.csv relative to ai_base.py, regardless of where the script is run from
        path = Path(__file__).resolve().parent.parent / "blocks.csv"
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        for row in reader:
            rows.append(",".join(row))
    return "\n".join(rows)


def ask_llm(source_text, prompt):
    """Send source_text + prompt to SmartScraperGraph, return raw result."""
    scraper = SmartScraperGraph(
        prompt=prompt,
        source=source_text,
        config=GRAPH_CONFIG,
    )
    return scraper.run()

def normalize_result(raw):
    """Unwrap whatever shape SmartScraperGraph returns into a list of dicts."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("content", "result", "data"):
            if isinstance(raw.get(key), list):
                return raw[key]
        return [raw]
    if isinstance(raw, str):
        cleaned = re.sub(r"```(?:json)?|```", "", raw).strip()
        return normalize_result(json.loads(cleaned))
    raise ValueError(f"Unexpected type: {type(raw)}")

def write_csv(records, fields=None):
    """Write list-of-dicts or list-of-lists to stdout as CSV."""
    writer = csv.writer(sys.stdout, lineterminator="\n")
    if not records:
        return
    if isinstance(records[0], dict):
        fields = fields or CSV_HEADERS
        for rec in records:
            writer.writerow([rec.get(f, "") for f in fields])
    else:
        for row in records:
            writer.writerow(row)