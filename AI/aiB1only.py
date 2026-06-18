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
You are given plain text describing one SpaceX Falcon 9 Block 1 or Block 1.1 booster and its flights.
 
The first line is: BOOSTER: <engine_id> | total_launches=<N>
Each FLIGHT line has columns separated by |:
  engine | version | launch_date | flight_no | payload | launch_pad | landing_result | fate
 
Return ONLY a JSON array of all flights. No markdown, no commentary.
 
Each object must have exactly these keys:
  engine         - booster serial e.g. B0003 or B1004
  block          - "Block 1" if version is v1.0, "Block 1.1" if version is v1.1
  flight_no      - e.g. F9-001
  flight_type    - "F9" or "FH" based on flight_no prefix
  launch_date    - parse to YYYY-MM-DD, else ""
  launch_pad     - location code from inside parentheses e.g. SLC-40, SLC-4E
  landing        - location code from inside parentheses e.g. LZ-1, JRTI, or "No attempt"
  turnaround     - always 0 (not available for Block 1/1.1)
  status         - outcome word BEFORE parentheses in landing_result e.g. "Success", "Failure".
                   If no landing was attempted use fate e.g. "Expended", "Destroyed"
  total_launches - integer from the BOOSTER line
 
Rules:
- Include every flight that has a flight_no matching F9-NNN or FH-NNN.
- Skip rows where flight_no is empty, a dash, or does not match that pattern.
- Replace unicode non-breaking hyphens with regular hyphens in location codes.
- If a value is empty use "" for strings and 0 for integers.
"""
 
# v1.0 serials B0001-B0007, v1.1 serials B1001-B1018
BLOCK1_RE = re.compile(r"^B(0\d{3}|10(0\d|1[0-8]))$")
 
 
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
    if block5_heading:
        try:
            stop_pos = html.index('id="Block_5"')
        except ValueError:
            stop_pos = len(html)
    else:
        stop_pos = len(html)
 
    print(f"Searching pre-Block5 tables in first {stop_pos} chars", file=sys.stderr)
    pre_soup = BeautifulSoup(html[:stop_pos], "html.parser")
    tables = pre_soup.find_all("table", class_="wikitable")
    print(f"Found {len(tables)} pre-Block5 wikitable(s)", file=sys.stderr)
    return [str(t) for t in tables]
 
 
MAX_FLIGHTS_PER_CALL = 10
 
 
def get_booster_chunks(table_html):
    rows = expand_rowspans(table_html)
    print(f"  Total expanded rows: {len(rows)}", file=sys.stderr)
 
    booster_groups = {}
    order = []
 
    for row in rows:
        if not row:
            continue
        cell0 = row[0].strip()
        if cell0.lower() in ("s/n", "engine", "serial", "type", ""):
            continue
        if not BLOCK1_RE.match(cell0):
            continue
        if cell0 not in booster_groups:
            booster_groups[cell0] = []
            order.append(cell0)
        booster_groups[cell0].append(row)
 
    print(f"  Block 1/1.1 booster groups found: {len(order)}", file=sys.stderr)
 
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
                f"BOOSTER: {booster_id} | total_launches={total}",
                "# Columns: engine | version | launch_date | flight_no | payload | launch_pad | landing | fate",
            ]
            for row in batch:
                lines.append("  FLIGHT: " + " | ".join(row))
 
            label = booster_id if total_batches == 1 else f"{booster_id} (batch {batch_num}/{total_batches})"
            chunks.append((label, "\n".join(lines)))
 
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
 
 
def is_valid(record):
    engine = str(record.get("engine", "")).strip()
    flight_no = str(record.get("flight_no", "")).strip()
    block = str(record.get("block", "")).strip().lower()
    status = str(record.get("status", "")).strip().lower()
 
    if block not in ("block 1", "block 1.1"):
        return False
    if not re.fullmatch(r"B[01]\d{3}", engine):
        return False
    if not re.match(r"F[H9]-\d+", flight_no):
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
            print(f"  Rate limit -- waiting {wait}s...", file=sys.stderr)
            time.sleep(wait)
            return call_llm(text, attempt + 1)
        if "Invalid json output" in err or "OUTPUT_PARSING_FAILURE" in err:
            print("  LLM returned invalid JSON, attempting repair...", file=sys.stderr)
            raw_text = re.search(r"Invalid json output: (.+)", err, re.DOTALL)
            if raw_text:
                return normalize_result(raw_text.group(1).strip())
        print(f"  LLM call failed: {err[:200]}", file=sys.stderr)
        return []
 
 
def main():
    print("Fetching HTML...", file=sys.stderr)
    html = fetch_html()
    soup = BeautifulSoup(html, "html.parser")
 
    table_htmls = get_pre_block5_tables(html, soup)
 
    all_booster_chunks = []
    for i, table_html in enumerate(table_htmls):
        chunks = get_booster_chunks(table_html)
        print(f"Table {i+1}: {len(chunks)} Block 1/1.1 boosters", file=sys.stderr)
        all_booster_chunks.extend(chunks)
 
    print(f"Total boosters to process: {len(all_booster_chunks)}", file=sys.stderr)
 
    all_records = []
    for i, (booster_id, chunk_text) in enumerate(all_booster_chunks):
        print(f"[{i+1}/{len(all_booster_chunks)}] {booster_id}...", file=sys.stderr)
        raw = call_llm(chunk_text)
        records = normalize_result(raw)
        before = len(records)
        records = [r for r in records if isinstance(r, dict) and is_valid(r)]
        print(f"  {before} extracted, {len(records)} valid", file=sys.stderr)
        all_records.extend(records)
        if i < len(all_booster_chunks) - 1:
            time.sleep(1)
 
    print(f"Total records: {len(all_records)}", file=sys.stderr)
 
    writer = csv.writer(sys.stdout, lineterminator="\n")
    for rec in all_records:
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
    print(f"Done. Wrote {len(all_records)} rows.", file=sys.stderr)
 
 
if __name__ == "__main__":
    main()