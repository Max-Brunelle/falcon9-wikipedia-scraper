import csv
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from scrapegraphai.graphs import SmartScraperGraph

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=BASE_DIR / ".env", override=True, encoding="utf-8")

api_key = os.getenv("OPENAI_API_KEY")
if not api_key:
    raise ValueError("OPENAI_API_KEY not found in .env")

URL = "https://en.wikipedia.org/wiki/List_of_Falcon_9_first-stage_boosters"

GRAPH_CONFIG = {
    "llm": {"api_key": api_key, "model": "openai/gpt-4o-mini"},
    "verbose": False,
    "headless": True,
}

BOOSTER_PROMPT = """
You are given plain text describing one SpaceX Falcon 9 Block 5 booster and its flights.

The first line is: BOOSTER: <engine_id> | Block 5 | total_launches=<N>
Each FLIGHT line has these columns separated by |:
  engine | launch_date | flight_no | turnaround | launch_pad | landing_result | booster_fate

Return ONLY a JSON array of all flights. No markdown, no commentary.

Each object must have exactly these keys:
  engine         - booster serial e.g. B1046
  block          - always "Block 5"
  flight_no      - e.g. F9-054 or FH-002
  flight_type    - "F9" or "FH" based on flight_no prefix
  launch_date    - parse to YYYY-MM-DD, else ""
  launch_pad     - location code from inside parentheses in launch_pad column e.g. SLC-40, LC-39A
  landing        - location code from inside parentheses in landing_result column e.g. LZ-1, OCISLY, ASOG, or "No attempt"
  turnaround     - integer days, 0 if — or missing
  status         - the outcome word BEFORE the parentheses in landing_result e.g. "Success", "Failure".
                   If landing_result has no parentheses use booster_fate e.g. "Expended", "Retired", "Destroyed in landing failure"
  total_launches - integer from the BOOSTER line

Rules:
- Start From the VERY FIRST FLIGHT line. Do not skip any rows.
- Include every single flight row in order, no exceptions. 
- Include every flight that has a launch_date or a landing_result.
- Exclude rows where BOTH launch_date is empty AND landing_result contains 'Awaiting'.
- Replace unicode non-breaking hyphens with regular hyphens in location codes.
- If a value is empty use "" for strings and 0 for integers.
"""

BOOSTER_RE = re.compile(r"^B\d{4}$")


def fetch_html():
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
    }
    resp = requests.get(URL, headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.text


def get_block5_table_chunks(html):
    """Slice the raw HTML to the Block 5 section and return each wikitable as a string."""
    block5_heading = soup.find("h3", id="Block_5")
    if not block5_heading:
        print("ERROR: h3#Block_5 not found", file=sys.stderr)
        return []

    stop_heading = block5_heading.find_next(["h2", "h3"],
                    id=lambda x: x and x != "Block_5")

    b5_pos   = html.index('id="Block_5"')
    stop_pos = html.index(f'id="{stop_heading["id"]}"') if stop_heading else len(html)
    print(f"Block 5 section: chars {b5_pos} to {stop_pos}", file=sys.stderr)

    block5_soup = BeautifulSoup(html[b5_pos:stop_pos], "html.parser")
    tables = []
    for table in block5_soup.find_all("table", class_="wikitable"):
        tables.append(str(table))
        print(f"  Table {len(tables)}: {len(str(table))} chars", file=sys.stderr)

    print(f"Tables found: {len(tables)}", file=sys.stderr)
    return tables


def expand_rowspans(table_html):
    """
    Expand rowspan/colspan cells so every logical row has all columns filled.
    Returns list of rows, each row is a list of cell text strings.
    """
    soup = BeautifulSoup(table_html, "html.parser")
    table = soup.find("table")
    if not table:
        return []

    expanded = []
    spans = {}  # col_index -> {text, remaining}

    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue

        row = []
        col_idx = 0

        def drain_spans():
            nonlocal col_idx
            while col_idx in spans:
                row.append(spans[col_idx]["text"])
                spans[col_idx]["remaining"] -= 1
                if spans[col_idx]["remaining"] == 0:
                    del spans[col_idx]
                col_idx += 1

        drain_spans()

        for cell in cells:
            drain_spans()
            text = re.sub(r"\[\d+\]", "", cell.get_text(" ", strip=True)).strip()
            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))

            for _ in range(colspan):
                row.append(text)
                if rowspan > 1:
                    spans[col_idx] = {"text": text, "remaining": rowspan - 1}
                col_idx += 1

        drain_spans()
        expanded.append(row)

    return expanded


MAX_FLIGHTS_PER_CALL = 10  # safe limit for gpt-4o-mini?

def get_booster_chunks(table_html):
    rows = expand_rowspans(table_html)

    print(f"  Total expanded rows: {len(rows)}", file=sys.stderr)
    if len(rows) > 1:
        print(f"  First data row: {rows[1]}", file=sys.stderr)

    booster_groups = {}
    order = []

    for row in rows:
        if not row:
            continue
        cell0 = row[0].strip()
        if cell0.lower() in ("s/n", "engine", "serial", "type", ""):
            continue
        if not BOOSTER_RE.match(cell0):
            continue
        if len(row) < 5 or not re.match(r"F[H9]-\d+", row[4].strip()):
            continue
        if cell0 not in booster_groups:
            booster_groups[cell0] = []
            order.append(cell0)
        booster_groups[cell0].append(row)

    print(f"  Booster groups found: {len(order)}", file=sys.stderr)

    chunks = []
    for booster_id in order:
        all_rows = booster_groups[booster_id]
        total = all_rows[0][2].strip() if len(all_rows[0]) > 2 else str(len(all_rows))

        flight_rows = [
            r for r in all_rows
            if len(r) <= 8 or "awaiting" not in r[8].lower()
        ]
        
        print(f"  {booster_id}: {len(all_rows)} raw rows → {len(flight_rows)} after filter", file=sys.stderr)
        
        if booster_id == "B1080":
            for r in flight_rows:
                print(f"    ROW: {r[3]} | {r[4]} | {r[8]} | {r[9]}", file=sys.stderr)

        expected = int(re.sub(r"[^\d]", "", total)) if total.isdigit() else 0
        if expected > 0 and len(flight_rows) < expected:
            print(f"  WARNING: {booster_id} has {len(flight_rows)} rows but total_launches={expected}", file=sys.stderr)

        if not flight_rows:
            print(f"  Skipping {booster_id} — no completed flights", file=sys.stderr)
            continue

        # Split into batches if booster has too many flights for one LLM call
        for batch_start in range(0, len(flight_rows), MAX_FLIGHTS_PER_CALL):
            batch = flight_rows[batch_start:batch_start + MAX_FLIGHTS_PER_CALL]
            batch_num = batch_start // MAX_FLIGHTS_PER_CALL + 1
            total_batches = (len(flight_rows) + MAX_FLIGHTS_PER_CALL - 1) // MAX_FLIGHTS_PER_CALL

            lines = [
                f"BOOSTER: {booster_id} | Block 5 | total_launches={total}",
                f"# Columns: engine | launch_date | flight_no | turnaround | launch_pad | landing | status"
            ]
            for row in batch:
                lines.append(
                f"  FLIGHT: {row[0]} | {row[3]} | {row[4]} | "
                f"{row[5]} | {row[7]} | {row[8]} | {row[9]}"
                )
            label = f"{booster_id}" if total_batches == 1 else f"{booster_id} (batch {batch_num}/{total_batches})"
            chunks.append((label, "\n".join(lines)))
    return chunks


def repair_json(text):
    """Attempt to fix common LLM JSON formatting mistakes."""
    # "key","value"  ->  "key":"value"
    text = re.sub(r'"(\w+)","', r'"\1":"', text)
    # "key"  "value"  ->  "key":"value"
    text = re.sub(r'"(\w+)"\s+"', r'"\1":"', text)
    return text


def normalize_result(raw):
    """Unwrap whatever shape SmartScraperGraph returns into a plain list of dicts."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("content", "result", "data"):
            if isinstance(raw.get(key), list):
                return raw[key]
        return [raw]
    if isinstance(raw, str):
        cleaned = re.sub(r"```(?:json)?|```", "", raw).strip()
        try:
            return normalize_result(json.loads(cleaned))
        except json.JSONDecodeError:
            repaired = repair_json(cleaned)
            try:
                return normalize_result(json.loads(repaired))
            except json.JSONDecodeError as e:
                print(f"  JSON repair failed: {e}", file=sys.stderr)
                matches = re.findall(r'\{[^{}]+\}', repaired)
                records = []
                for m in matches:
                    try:
                        records.append(json.loads(m))
                    except json.JSONDecodeError:
                        pass
                print(f"  Salvaged {len(records)} records via regex", file=sys.stderr)
                return records
    raise ValueError(f"Unexpected type: {type(raw)}")


def is_valid(record):
    engine   = str(record.get("engine", "")).strip()
    flight_no = str(record.get("flight_no", "")).strip()
    status   = str(record.get("status", "")).strip().lower()
    block    = str(record.get("block", "")).strip().lower()

    if block != "block 5":
        return False
    if not re.fullmatch(r"B\d{4}", engine):
        return False
    if "xxx" in flight_no.lower():
        return False
    if "awaiting" in status or "planned" in status:
        return False
    return True


def call_llm(text, attempt=0):
    scraper = SmartScraperGraph(
        prompt=BOOSTER_PROMPT,
        source=text,
        config=GRAPH_CONFIG,
    )
    try:
        return scraper.run()
    except Exception as e:
        err = str(e)
        if "rate_limit" in err.lower() or "429" in err:
            wait = 30 + attempt * 20
            print(f"  Rate limit — waiting {wait}s...", file=sys.stderr)
            time.sleep(wait)
            return call_llm(text, attempt + 1)
        if "Invalid json output" in err or "OUTPUT_PARSING_FAILURE" in err:
            print("  LLM returned invalid JSON, attempting repair...", file=sys.stderr)
            raw_text = re.search(r'Invalid json output: (.+)', err, re.DOTALL)
            if raw_text:
                return normalize_result(raw_text.group(1).strip())
        print(f"  LLM call failed: {err[:200]}", file=sys.stderr)
        return [] 


def main():
    global soup

    print("Fetching HTML...", file=sys.stderr)
    html = fetch_html()
    soup = BeautifulSoup(html, "html.parser")

    # Get the two Block 5 wikitables as raw HTML strings
    table_htmls = get_block5_table_chunks(html)

    # Sub-chunk each table into one text blob per booster
    all_booster_chunks = []
    for i, table_html in enumerate(table_htmls):
        chunks = get_booster_chunks(table_html)
        print(f"Table {i+1}: {len(chunks)} boosters", file=sys.stderr)
        all_booster_chunks.extend(chunks)

    print(f"Total boosters to process: {len(all_booster_chunks)}", file=sys.stderr)


    all_records = []
    for i, (booster_id, chunk_text) in enumerate(all_booster_chunks):
        print(f"[{i+1}/{len(all_booster_chunks)}] {booster_id}...", file=sys.stderr)
        raw = call_llm(chunk_text)
        records = normalize_result(raw)
        before = len(records)
        records = [r for r in records if isinstance(r, dict) and is_valid(r)]
        expected_count = len([l for l in chunk_text.split('\n') if l.strip().startswith('FLIGHT:')])
        # Retry Logic, ensure that 600+ rows are returned each time.
        if len(records) < expected_count * 0.8:
            print(f"  Under-delivered ({len(records)}/{expected_count}), retrying...", file=sys.stderr)
            time.sleep(3)
            raw = call_llm(chunk_text)
            records2 = normalize_result(raw)
            records2 = [r for r in records2 if isinstance(r, dict) and is_valid(r)]
            if len(records2) > len(records):
                records = records2
                print(f"  Retry improved: {len(records)} records", file=sys.stderr)

        print(f"  {before} extracted, {len(records)} valid", file=sys.stderr)
        all_records.extend(records)
        if i < len(all_booster_chunks) - 1:
            time.sleep(1)

    print(f"Total records: {len(all_records)}", file=sys.stderr)

    writer = csv.writer(sys.stdout, lineterminator="\n")
    for rec in all_records:
        writer.writerow([
            rec.get("engine", ""),
            rec.get("block", "Block 5"),
            rec.get("flight_no", ""),
            rec.get("flight_type", ""),
            rec.get("launch_date", ""),
            rec.get("launch_pad", ""),
            rec.get("landing", ""),
            int(rec.get("turnaround") or 0),
            rec.get("status", ""),
            int(rec.get("total_launches") or 0),
        ])
    print(f"Done. Wrote {len(all_records)} rows.", file=sys.stderr)


if __name__ == "__main__":
    main()