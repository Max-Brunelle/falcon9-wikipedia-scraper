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

B4_PROMPT = """
You are given plain text describing one SpaceX Falcon 9 Block 4 booster and its flights.

The first line is: BOOSTER: <engine_id> | Block 4 | total_launches=<N>
Each FLIGHT line has columns separated by |:
  engine | version | launch_date | flight_no | turnaround | payload | launch_pad | landing_result | fate

Return ONLY a JSON array of all flights. No markdown, no commentary.

Each object must have exactly these keys:
  engine         - booster serial e.g. B1036
  block          - always "Block 4"
  flight_no      - e.g. F9-054 or FH-002
  flight_type    - "F9" or "FH" based on flight_no prefix
  launch_date    - parse to YYYY-MM-DD, else ""
  launch_pad     - location code from inside parentheses e.g. SLC-40, LC-39A
  landing        - location code from inside parentheses e.g. LZ-1, OCISLY, or "No attempt"
  turnaround     - integer days, 0 if missing or a dash
  status         - outcome word BEFORE parentheses in landing_result e.g. "Success", "Failure".
                   If no parentheses use fate e.g. "Expended", "Retired", "Destroyed"
  total_launches - integer from the BOOSTER line

Rules:
- Include every flight that has a flight_no matching F9-NNN or FH-NNN.
- Skip rows where flight_no is empty, a dash, or does not match that pattern.
- Replace unicode non-breaking hyphens with regular hyphens in location codes.
- If a value is empty use "" for strings and 0 for integers.
"""

B5_PROMPT = """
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
  launch_pad     - location code from inside parentheses e.g. SLC-40, LC-39A
  landing        - location code from inside parentheses e.g. LZ-1, OCISLY, ASOG, or "No attempt"
  turnaround     - integer days, 0 if missing or a dash
  status         - the outcome word BEFORE the parentheses in landing_result e.g. "Success", "Failure".
                   If landing_result has no parentheses use booster_fate e.g. "Expended", "Retired", "Destroyed in landing failure"
  total_launches - integer from the BOOSTER line

Rules:
- Start from the VERY FIRST FLIGHT line. Do not skip any rows.
- Include every single flight row in order, no exceptions.
- Include every flight that has a launch_date or a landing_result.
- Exclude rows where BOTH launch_date is empty AND landing_result contains 'Awaiting'.
- Replace unicode non-breaking hyphens with regular hyphens in location codes.
- If a value is empty use "" for strings and 0 for integers.
"""

BLOCK4_RE = re.compile(r"^B10([2-3]\d|4[0-8]|1[9])$")


def is_block5(serial):
    m = re.match(r"^B1(\d{3})$", serial)
    if not m:
        return False
    return int(m.group(1)) >= 49


MAX_FLIGHTS_PER_CALL = 10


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


def expand_rowspans(table_html):
    soup = BeautifulSoup(table_html, "html.parser")
    table = soup.find("table")
    if not table:
        return []
    expanded = []
    spans = {}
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


def get_pre_block5_tables(html, soup):
    block5_heading = soup.find(["h2", "h3"], id="Block_5")
    stop_pos = len(html)
    if block5_heading:
        try:
            stop_pos = html.index('id="Block_5"')
        except ValueError:
            pass
    pre_soup = BeautifulSoup(html[:stop_pos], "html.parser")
    tables = pre_soup.find_all("table", class_="wikitable")
    print(f"Pre-Block5 wikitables found: {len(tables)}", file=sys.stderr)
    return [str(t) for t in tables]


def get_block5_tables(html, soup):
    block5_heading = soup.find(["h2", "h3"], id="Block_5")
    if not block5_heading:
        return []
    stop_heading = block5_heading.find_next(
        ["h2", "h3"], id=lambda x: x and x != "Block_5"
    )
    try:
        start_pos = html.index('id="Block_5"')
    except ValueError:
        return []
    stop_pos = html.index(f'id="{stop_heading["id"]}"') if stop_heading else len(html)
    b5_soup = BeautifulSoup(html[start_pos:stop_pos], "html.parser")
    tables = b5_soup.find_all("table", class_="wikitable")
    print(f"Block5 wikitables found: {len(tables)}", file=sys.stderr)
    return [str(t) for t in tables]


def chunks_from_block4(table_html):
    rows = expand_rowspans(table_html)
    booster_groups = {}
    order = []
    for row in rows:
        if not row:
            continue
        cell0 = row[0].strip()
        if cell0.lower() in ("s/n", "engine", "serial", "type", ""):
            continue
        if not BLOCK4_RE.match(cell0):
            continue
        if cell0 not in booster_groups:
            booster_groups[cell0] = []
            order.append(cell0)
        booster_groups[cell0].append(row)
    print(f"  Block 4 booster groups: {len(order)}", file=sys.stderr)

    chunks = []
    for booster_id in order:
        all_rows = booster_groups[booster_id]
        flight_count = sum(
            1 for r in all_rows
            if any(re.match(r"F[H9]-\d+", c.strip()) for c in r)
        )
        total = str(flight_count) if flight_count > 0 else "1"
        for batch_start in range(0, len(all_rows), MAX_FLIGHTS_PER_CALL):
            batch = all_rows[batch_start:batch_start + MAX_FLIGHTS_PER_CALL]
            batch_num = batch_start // MAX_FLIGHTS_PER_CALL + 1
            total_batches = (len(all_rows) + MAX_FLIGHTS_PER_CALL - 1) // MAX_FLIGHTS_PER_CALL
            lines = [
                f"BOOSTER: {booster_id} | Block 4 | total_launches={total}",
                "# Columns: engine | version | launch_date | flight_no | turnaround | payload | launch_pad | landing | fate",
            ]
            for row in batch:
                lines.append("  FLIGHT: " + " | ".join(row))
            label = booster_id if total_batches == 1 else f"{booster_id} (batch {batch_num}/{total_batches})"
            chunks.append((label, "\n".join(lines), "Block 4"))
    return chunks


def chunks_from_block5(table_html):
    rows = expand_rowspans(table_html)
    booster_groups = {}
    order = []
    for row in rows:
        if not row:
            continue
        cell0 = row[0].strip()
        if cell0.lower() in ("s/n", "engine", "serial", "type", ""):
            continue
        if not is_block5(cell0):
            continue
        if len(row) < 5 or not re.match(r"F[H9]-\d+", row[4].strip()):
            continue
        if cell0 not in booster_groups:
            booster_groups[cell0] = []
            order.append(cell0)
        booster_groups[cell0].append(row)
    print(f"  Block 5 booster groups: {len(order)}", file=sys.stderr)

    chunks = []
    for booster_id in order:
        all_rows = booster_groups[booster_id]
        total = all_rows[0][2].strip() if len(all_rows[0]) > 2 else str(len(all_rows))
        flight_rows = [
            r for r in all_rows
            if len(r) <= 8 or "awaiting" not in r[8].lower()
        ]
        if not flight_rows:
            continue
        for batch_start in range(0, len(flight_rows), MAX_FLIGHTS_PER_CALL):
            batch = flight_rows[batch_start:batch_start + MAX_FLIGHTS_PER_CALL]
            batch_num = batch_start // MAX_FLIGHTS_PER_CALL + 1
            total_batches = (len(flight_rows) + MAX_FLIGHTS_PER_CALL - 1) // MAX_FLIGHTS_PER_CALL
            lines = [
                f"BOOSTER: {booster_id} | Block 5 | total_launches={total}",
                "# Columns: engine | launch_date | flight_no | turnaround | launch_pad | landing | status",
            ]
            for row in batch:
                lines.append(
                    f"  FLIGHT: {row[0]} | {row[3]} | {row[4]} | "
                    f"{row[5]} | {row[7]} | {row[8]} | {row[9]}"
                )
            label = booster_id if total_batches == 1 else f"{booster_id} (batch {batch_num}/{total_batches})"
            chunks.append((label, "\n".join(lines), "Block 5"))
    return chunks


def repair_json(text):
    text = re.sub(r'"(\w+)","', r'"\1":"', text)
    text = re.sub(r'"(\w+)"\s+"', r'"\1":"', text)
    return text


def normalize_result(raw):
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


def is_valid(record, block_label):
    engine = str(record.get("engine", "")).strip()
    flight_no = str(record.get("flight_no", "")).strip()
    block = str(record.get("block", "")).strip().lower()
    status = str(record.get("status", "")).strip().lower()

    if "awaiting" in status or "planned" in status:
        return False
    if not re.match(r"F[H9]-\d+", flight_no):
        return False
    if block != block_label.lower():
        return False
    # Engine must be a valid Bxxxx serial — reject garbage like "2" or ""
    if not re.fullmatch(r"B\d{4}", engine):
        return False
    if block_label == "Block 4":
        return bool(BLOCK4_RE.match(engine))
    if block_label == "Block 5":
        return is_block5(engine)
    return True


def call_llm(prompt, text, attempt=0):
    scraper = SmartScraperGraph(
        prompt=prompt,
        source=text,
        config=GRAPH_CONFIG,
    )
    try:
        return scraper.run()
    except Exception as e:
        err = str(e)
        if "rate_limit" in err.lower() or "429" in err:
            wait = 30 + attempt * 20
            print(f"  Rate limit -- waiting {wait}s...", file=sys.stderr)
            time.sleep(wait)
            return call_llm(prompt, text, attempt + 1)
        if "Invalid json output" in err or "OUTPUT_PARSING_FAILURE" in err:
            raw_text = re.search(r"Invalid json output: (.+)", err, re.DOTALL)
            if raw_text:
                return normalize_result(raw_text.group(1).strip())
        print(f"  LLM call failed: {err[:200]}", file=sys.stderr)
        return []


def main():
    print("Fetching HTML...", file=sys.stderr)
    html = fetch_html()
    soup = BeautifulSoup(html, "html.parser")

    all_chunks = []

    # Block 4 only (turnaround reports exclude Block 1/1.1)
    pre_tables = get_pre_block5_tables(html, soup)
    for thtml in pre_tables:
        rows_sample = expand_rowspans(thtml)
        for row in rows_sample[1:4]:
            if row and BLOCK4_RE.match(row[0].strip()):
                all_chunks.extend(chunks_from_block4(thtml))
                break

    # Block 5
    b5_tables = get_block5_tables(html, soup)
    for thtml in b5_tables:
        all_chunks.extend(chunks_from_block5(thtml))

    print(f"Total chunks to process: {len(all_chunks)}", file=sys.stderr)

    all_records = []
    for i, (booster_id, chunk_text, block_label) in enumerate(all_chunks):
        print(f"[{i+1}/{len(all_chunks)}] {booster_id}...", file=sys.stderr)
        prompt = B4_PROMPT if block_label == "Block 4" else B5_PROMPT
        raw = call_llm(prompt, chunk_text)
        records = normalize_result(raw)
        before = len(records)
        records = [r for r in records if isinstance(r, dict) and is_valid(r, block_label)]
        print(f"  {before} extracted, {len(records)} valid", file=sys.stderr)
        all_records.extend(records)
        if i < len(all_chunks) - 1:
            time.sleep(1)

    print(f"Total records: {len(all_records)}", file=sys.stderr)

    from datetime import datetime
    from collections import defaultdict

    # Filter to Block 4/5 F9-only completed flights with a valid launch date
    eligible = [
        r for r in all_records
        if r.get("block", "") in ("Block 4", "Block 5")
        and r.get("flight_type", "").upper() == "F9"
        and r.get("launch_date", "")
    ]

    # Group flights by engine and sort by launch date, then compute real turnarounds
    engine_flights = defaultdict(list)
    for r in eligible:
        try:
            dt = datetime.strptime(r["launch_date"], "%Y-%m-%d")
            engine_flights[r["engine"]].append((dt, r))
        except ValueError:
            pass

    # Build list of (computed_turnaround, record) for each non-first flight
    computed = []
    for engine, flights in engine_flights.items():
        flights.sort(key=lambda x: x[0])
        for idx in range(1, len(flights)):
            prev_dt, _ = flights[idx - 1]
            curr_dt, rec = flights[idx]
            days = (curr_dt - prev_dt).days
            if 0 < days <= 800:
                computed.append((days, rec))

    if not computed:
        print("No eligible records found.", file=sys.stderr)
        return

    best = max(days for days, _ in computed)
    candidates = [rec for days, rec in computed if days == best]
    # Patch the turnaround field with the computed value
    for rec in candidates:
        rec["turnaround"] = best

    print(f"Longest turnaround: {best} days ({len(candidates)} record(s))", file=sys.stderr)

    writer = csv.writer(sys.stdout, lineterminator="\n")
    for rec in candidates:
        writer.writerow([
            rec.get("engine", ""),
            rec.get("block", ""),
            rec.get("flight_no", ""),
            rec.get("flight_type", ""),
            rec.get("launch_date", ""),
            rec.get("launch_pad", ""),
            rec.get("landing", ""),
            int(rec.get("turnaround") or 0),
            rec.get("status", ""),
            int(rec.get("total_launches") or 0),
        ])
    print(f"Done. Wrote {len(candidates)} row(s).", file=sys.stderr)


if __name__ == "__main__":
    main()