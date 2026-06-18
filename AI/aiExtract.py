import csv
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from scrapegraphai.graphs import SmartScraperGraph

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
OUTPUT_CSV = BASE_DIR / "aiBlocks.csv"

# Load .env from the same folder as this script
load_dotenv(dotenv_path=ENV_PATH, override=True, encoding="utf-8")

api_key = os.getenv("OPENAI_API_KEY")
if not api_key:
    raise ValueError(f"OPENAI_API_KEY not found in {ENV_PATH}")

URL = "https://en.wikipedia.org/wiki/List_of_Falcon_9_first-stage_boosters"

graph_config = {
    "llm": {
        "api_key": api_key,
        "model": "openai/gpt-4o-mini",
    },
    "verbose": True,
    "headless": True,
}

prompt = """
Extract launch-history records from the Wikipedia page for Falcon 9 first-stage boosters.

Return ONLY structured JSON as a list of records.
Do not include commentary or explanations.

Each record must contain these exact keys:
engine
block
flight_no
flight_type
launch_date
launch_pad
landing
turnaround
status
total_launches

Rules:
- Include only real launch-history records for Block 1, Block 1.1, Block 4, and Block 5 boosters.
- Exclude placeholder flights such as F9-xxx and FH-xxx.
- Exclude future or planned rows such as "Awaiting Launch".
- flight_type must be either F9 or FH.
- launch_date must be YYYY-MM-DD if available, otherwise empty string.
- turnaround must be an integer. Use 0 if missing.
- total_launches must be an integer for that booster.
- Normalize block values to one of:
  v1.0
  v1.1
  Block 4
  Block 5
"""

def safe_int(value):
    try:
        return int(str(value).strip())
    except Exception:
        return 0


def clean_str(value):
    if value is None:
        return ""
    return str(value).strip()


def normalize_result(result):
    """
    ScrapeGraphAI may return:
    - a list of dicts
    - a dict with 'result'
    - a dict with 'data'
    - a string containing JSON
    """
    if isinstance(result, list):
        return result

    if isinstance(result, dict):
        if isinstance(result.get("result"), list):
            return result["result"]
        if isinstance(result.get("data"), list):
            return result["data"]
        return [result]

    if isinstance(result, str):
        parsed = json.loads(result)
        return normalize_result(parsed)

    raise ValueError(f"Unexpected ScrapeGraphAI result type: {type(result)}")


def filter_record(record):
    flight_no = clean_str(record.get("flight_no", ""))
    status = clean_str(record.get("status", ""))

    if "xxx" in flight_no.lower():
        return False
    if "awaiting launch" in status.lower():
        return False
    return True


def normalize_record(record):
    return {
        "engine": clean_str(record.get("engine", "")),
        "block": clean_str(record.get("block", "")),
        "flight_no": clean_str(record.get("flight_no", "")),
        "flight_type": clean_str(record.get("flight_type", "")),
        "launch_date": clean_str(record.get("launch_date", "")),
        "launch_pad": clean_str(record.get("launch_pad", "")),
        "landing": clean_str(record.get("landing", "")),
        "turnaround": safe_int(record.get("turnaround", 0)),
        "status": clean_str(record.get("status", "")),
        "total_launches": safe_int(record.get("total_launches", 0)),
    }


def main():
    print(f"Using .env: {ENV_PATH}")
    print(f"Writing CSV to: {OUTPUT_CSV}")

    scraper = SmartScraperGraph(
        prompt=prompt,
        source=URL,
        config=graph_config,
    )

    raw_result = scraper.run()
    records = normalize_result(raw_result)
    records = [normalize_record(r) for r in records if isinstance(r, dict)]
    records = [r for r in records if filter_record(r)]

    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        for r in records:
            writer.writerow([
                r["engine"],
                r["block"],
                r["flight_no"],
                r["flight_type"],
                r["launch_date"],
                r["launch_pad"],
                r["landing"],
                r["turnaround"],
                r["status"],
                r["total_launches"],
            ])

    print(f"Wrote {len(records)} rows to {OUTPUT_CSV.name}")


if __name__ == "__main__":
    main()