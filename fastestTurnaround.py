from report_utils import read_rows, print_rows, safe_int

rows = read_rows("Blocks.csv")
eligible = [r for r in rows if len(r) > 7 and r[1] in ("Block 4", "Block 5")]

positive = [r for r in eligible if safe_int(r[7]) > 0]

if positive:
    best = min(safe_int(r[7]) for r in positive)
    print_rows([r for r in positive if safe_int(r[7]) == best])
elif eligible:
    best = min(safe_int(r[7]) for r in eligible)
    print_rows([r for r in eligible if safe_int(r[7]) == best])