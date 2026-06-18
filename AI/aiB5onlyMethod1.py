import csv
import json
import os
import re
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from scrapegraphai.graphs import SmartScraperGraph

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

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
Extract ONLY Block 5 booster launch-history records from the Wikipedia page
'List of Falcon 9 first-stage boosters'.

Return ONLY structured JSON as a list of records.
Do not include commentary, markdown, or explanations.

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
- Include only Block 5 records.
- Exclude Block 1, Block 1.1, Full Thrust, and Block 4 rows.
- Exclude placeholder flights such as F9-xxx and FH-xxx.
- Exclude future/planned rows such as 'Awaiting Launch'.
- flight_type must be either F9 or FH.
- flight_no must preserve Falcon format such as F9-054 or FH-002.
- launch_date must be YYYY-MM-DD if available, otherwise empty string.
- launch_pad should be a location such as SLC-40, LC-39A, SLC-4E.
- landing should be a location or short landing result such as LZ-1, JRTI, OCISLY, ASOG, No attempt.
- turnaround must be an integer. Use 0 if missing.
- total_launches must be an integer for that booster.
- block must be exactly 'Block 5'.
- The engine value must be the booster serial number beginning with B, such as B1046, B1051, B1067.
- Do not use generic engine model names like Merlin 1D.
- Exclude any row where engine is not a booster ID like B####.
"""

def clean_str(value):
    if value is None:
        return ""
    return str(value).strip()

def safe_int(value):
    try:
        return int(str(value).strip())
    except Exception:
        return 0

def normalize_result(result):
    if isinstance(result, list):
        return result

    if isinstance(result, dict):
        if isinstance(result.get("content"), list):
            return result["content"]
        if isinstance(result.get("result"), list):
            return result["result"]
        if isinstance(result.get("data"), list):
            return result["data"]
        return [result]

    if isinstance(result, str):
        parsed = json.loads(result)
        return normalize_result(parsed)

    raise ValueError(f"Unexpected result type: {type(result)}")

def looks_like_booster_id(engine):
    engine = clean_str(engine)
    return bool(re.fullmatch(r"B\d{4}(?:\s*\[\s*\d+\s*\])?", engine))

def keep_record(record):
    engine = clean_str(record.get("engine", ""))
    flight_no = clean_str(record.get("flight_no", ""))
    status = clean_str(record.get("status", ""))
    block = clean_str(record.get("block", ""))

    if block.lower() != "block 5":
        return False
    if not looks_like_booster_id(engine):
        return False
    if "xxx" in flight_no.lower():
        return False
    if "awaiting launch" in status.lower():
        return False
    return True

def normalize_record(record):
    engine = clean_str(record.get("engine", ""))
    flight_no = clean_str(record.get("flight_no", ""))
    flight_type = clean_str(record.get("flight_type", ""))

    if flight_no.isdigit():
        if flight_type == "FH":
            flight_no = f"FH-{int(flight_no):03d}"
        else:
            flight_no = f"F9-{int(flight_no):03d}"

    return [
        engine,
        "Block 5",
        flight_no,
        flight_type,
        clean_str(record.get("launch_date", "")),
        clean_str(record.get("launch_pad", "")),
        clean_str(record.get("landing", "")),
        safe_int(record.get("turnaround", 0)),
        clean_str(record.get("status", "")),
        safe_int(record.get("total_launches", 0)),
    ]

def main():
    scraper = SmartScraperGraph(
        prompt=prompt,
        source=URL,
        config=graph_config,
    )

    raw_result = None

    for attempt in range(3):
        try:
            raw_result = scraper.run()
            break
        except Exception as e:
            error_text = str(e).lower()
            if "rate_limit" in error_text or "429" in error_text:
                wait = 20 + attempt * 15
                print(f"Rate limit hit, waiting {wait}s...", file=sys.stderr)
                time.sleep(wait)
            else:
                raise

    if raw_result is None:
        raise RuntimeError("Failed after retries")

    records = normalize_result(raw_result)
    print(f"records count before filter: {len(records)}", file=sys.stderr)

    records = [r for r in records if isinstance(r, dict) and keep_record(r)]
    print(f"records count after filter: {len(records)}", file=sys.stderr)

    rows = [normalize_record(r) for r in records]

    writer = csv.writer(sys.stdout, lineterminator="\n")
    for row in rows:
        writer.writerow(row)

if __name__ == "__main__":
    main()