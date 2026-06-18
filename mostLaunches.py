from report_utils import read_rows, print_rows, safe_int

rows = read_rows("Blocks.csv")
eligible = [r for r in rows if len(r) > 9 and r[1] in ("Block 4", "Block 5")]

if eligible:
    best = max(safe_int(r[9]) for r in eligible)
    seen = set()
    result = []
    for r in eligible:
        if safe_int(r[9]) == best and r[0] not in seen:
            seen.add(r[0])
            result.append(r)
    print_rows(result)