import csv
import re
import sys
from datetime import datetime

import requests
from bs4 import BeautifulSoup

sys.stdout.reconfigure(encoding="utf-8")

URL = "https://en.wikipedia.org/wiki/List_of_Falcon_9_first-stage_boosters"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


def clean_text(text):
    if text is None:
        return ""

    text = str(text)

    replacements = {
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\xa0": " ",
        "\u2009": " ",
        "\u202f": " ",
        "├ù": "×",
    }

    for old, new in replacements.items():
        text = text.replace(old, new)

    text = re.sub(r"\[\d+\]", "", text)
    text = " ".join(text.split())
    return text.strip()


def clean_date(date_str):
    date_str = clean_text(date_str)
    date_str = re.sub(r"\(.*?\)", "", date_str).strip()

    formats = [
        "%B %d, %Y",
        "%d %B %Y",
        "%b %d, %Y",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue

    return ""


def extract_flight_type(flight_no):
    flight_no = clean_text(flight_no)
    if flight_no.startswith("FH-"):
        return "FH"
    if flight_no.startswith("F9-"):
        return "F9"
    return ""


def is_real_launch_flight(flight_no):
    flight_no = clean_text(flight_no)
    return flight_no.startswith("F9-") or flight_no.startswith("FH-")


def normalize_block(raw_block, section_name="", flight_type="F9"):
    raw = clean_text(raw_block).lower()
    sec = clean_text(section_name).lower()

    if "block 5" in sec:
        return "Block 5"
    if "block 4" in sec or "full thrust" in sec:
        return "Block 4"
    if "v1.1" in sec:
        return "v1.1"
    if "v1.0" in sec:
        return "v1.0"

    if "b5" in raw or "block 5" in raw:
        return "Block 5"
    if "b4" in raw or "block 4" in raw:
        return "Block 4"
    if raw in ("ft", "full thrust"):
        return "Block 4" if flight_type == "F9" else "Block 5"
    if "fh core" in raw or "fh side" in raw or raw.startswith("fh"):
        return "Block 5"
    if "v1.1" in raw:
        return "v1.1"
    if "v1.0" in raw or "block 1" in raw:
        return "v1.0"

    return clean_text(raw_block)


def extract_location(text):
    """
    Examples:
    'Success (SLC-40)' -> 'SLC-40'
    'Failure (OCISLY)' -> 'OCISLY'
    'No attempt' -> 'No attempt'
    """
    text = clean_text(text)
    match = re.search(r"\(([^()]*)\)", text)
    if match:
        return clean_text(match.group(1))
    return text


def extract_status(text):
    """
    Normalize landing/fate status to the part before parentheses when possible.
    Example:
    'Success (LZ-1)' -> 'Success'
    """
    text = clean_text(text)
    if "(" in text:
        return clean_text(text.split("(", 1)[0])
    return text


def find_section_name_for_table(table):
    node = table
    while True:
        node = node.find_previous(["h3", "h4"])
        if node is None:
            return ""
        headline = clean_text(node.get_text(" ", strip=True))
        low = headline.lower()
        if (
            "v1.0" in low
            or "v1.1" in low
            or "full thrust" in low
            or "block 5" in low
        ):
            return headline


def build_expanded_rows(table):
    """
    Expands rowspan cells so each logical row has all visible columns.
    """
    expanded_rows = []
    spans = {}  # col_index -> {"text": ..., "remaining": ...}

    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue

        row = []
        col_idx = 0

        # fill active rowspans before placing new cells
        while col_idx in spans:
            row.append(spans[col_idx]["text"])
            spans[col_idx]["remaining"] -= 1
            if spans[col_idx]["remaining"] == 0:
                del spans[col_idx]
            col_idx += 1

        for cell in cells:
            # if a rowspan occupies this column, advance first
            while col_idx in spans:
                row.append(spans[col_idx]["text"])
                spans[col_idx]["remaining"] -= 1
                if spans[col_idx]["remaining"] == 0:
                    del spans[col_idx]
                col_idx += 1

            text = clean_text(cell.get_text(" ", strip=True))
            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))

            for _ in range(colspan):
                row.append(text)
                if rowspan > 1:
                    spans[col_idx] = {"text": text, "remaining": rowspan - 1}
                col_idx += 1

        # append any remaining span cells at end of row if contiguous
        while col_idx in spans:
            row.append(spans[col_idx]["text"])
            spans[col_idx]["remaining"] -= 1
            if spans[col_idx]["remaining"] == 0:
                del spans[col_idx]
            col_idx += 1

        expanded_rows.append(row)

    return expanded_rows

def should_skip_record(flight_no, status):
    flight_no = clean_text(flight_no).lower()
    status = clean_text(status).lower()

    if "xxx" in flight_no:
        return True
    if "awaiting launch" in status:
        return True

    return False

def parse_standard_table(table, section_name):
    """
    Earlier tables generally expand to:
    0 engine, 1 block, 2 date, 3 flight, 4 payload, 5 launch, 6 landing, 7 fate
    """
    records = []
    rows = build_expanded_rows(table)

    for texts in rows:
        if len(texts) < 8:
            continue

        joined = " | ".join(texts).lower()
        if "flight no." in joined or "launch date" in joined or "s/n" in joined:
            continue

        flight_no = clean_text(texts[3])
        if not is_real_launch_flight(flight_no):
            continue

        flight_type = extract_flight_type(flight_no)
        engine = clean_text(texts[0])
        block = normalize_block(texts[1], section_name, flight_type)
        launch_date = clean_date(texts[2])

        # Explicit payload ignore to avoid it leaking into launch_pad
        payload = clean_text(texts[4])  # intentionally unused
        _ = payload

        launch_info = clean_text(texts[5])
        landing_info = clean_text(texts[6])
        fate_info = clean_text(texts[7])

        launch_pad = extract_location(launch_info)
        landing_location = extract_location(landing_info)

        # assignment allows 0 for early boosters
        turnaround = 0

        # For early/standard tables, use fate column as status
        status = fate_info

        if should_skip_record(flight_no, status):
            continue

        if not engine:
            continue

        records.append({
            "engine": engine,
            "block": block,
            "flight_no": flight_no,
            "flight_type": flight_type,
            "launch_date": launch_date,
            "launch_pad": launch_pad,
            "landing": landing_location,
            "turnaround": turnaround,
            "status": status,
        })

    return records


def parse_block5_table(table, section_name):
    """
    Block 5 table generally expands to:
    0 engine, 1 block, 2 launches, 3 date, 4 flight, 5 payload,
    6 launch, 7 landing, 8 turnaround, 9 fate
    """
    records = []
    rows = build_expanded_rows(table)

    for texts in rows:
        joined = " | ".join(texts).lower()
        if "flight no." in joined or "launch date" in joined or "s/n" in joined:
            continue

        if len(texts) < 10:
            continue

        flight_no = clean_text(texts[4])
        if not is_real_launch_flight(flight_no):
            continue

        flight_type = extract_flight_type(flight_no)
        engine = clean_text(texts[0])
        block = normalize_block(texts[1], section_name, flight_type)
        launch_date = clean_date(texts[3])

        payload = clean_text(texts[5])  # intentionally unused
        _ = payload

        launch_info = clean_text(texts[6])
        landing_info = clean_text(texts[7])
        turnaround_text = clean_text(texts[8])

        launch_pad = extract_location(launch_info)
        landing_location = extract_location(landing_info)

        turn_match = re.search(r"\d+", turnaround_text)
        turnaround = int(turn_match.group()) if turn_match else 0

        status = extract_status(landing_info)

        if should_skip_record(flight_no, status):
            continue

        if not engine:
            continue

        records.append({
            "engine": engine,
            "block": "Block 5" if block == "" else block,
            "flight_no": flight_no,
            "flight_type": flight_type,
            "launch_date": launch_date,
            "launch_pad": launch_pad,
            "landing": landing_location,
            "turnaround": turnaround,
            "status": status,
        })

    return records


def fetch_records():
    response = requests.get(URL, headers=HEADERS, timeout=30)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    tables = soup.find_all("table", class_="wikitable")

    all_records = []

    for table in tables:
        section_name = find_section_name_for_table(table).lower()

        if "block 5" in section_name:
            all_records.extend(parse_block5_table(table, section_name))
        elif (
            "v1.0" in section_name
            or "v1.1" in section_name
            or "full thrust" in section_name
        ):
            all_records.extend(parse_standard_table(table, section_name))

    # dedupe
    seen = set()
    unique_records = []
    for rec in all_records:
        key = (
            rec["engine"],
            rec["flight_no"],
            rec["launch_date"],
            rec["launch_pad"],
            rec["landing"],
            rec["status"],
        )
        if key not in seen:
            seen.add(key)
            unique_records.append(rec)

    return unique_records


def add_total_launch_counts(records):
    counts = {}
    for rec in records:
        counts[rec["engine"]] = counts.get(rec["engine"], 0) + 1

    for rec in records:
        rec["total_launches"] = counts[rec["engine"]]

    return records


def sort_records(records):
    def sort_key(rec):
        try:
            dt = datetime.strptime(rec["launch_date"], "%Y-%m-%d")
        except ValueError:
            dt = datetime.max
        return (rec["engine"], dt, rec["flight_no"])

    return sorted(records, key=sort_key)


def main():
    records = fetch_records()
    records = add_total_launch_counts(records)
    records = sort_records(records)

    writer = csv.writer(sys.stdout, lineterminator="\n")

    for rec in records:
        writer.writerow([
            rec["engine"],
            rec["block"],
            rec["flight_no"],
            rec["flight_type"],
            rec["launch_date"],
            rec["launch_pad"],
            rec["landing"],
            rec["turnaround"],
            rec["status"],
            rec["total_launches"],
        ])


if __name__ == "__main__":
    main()