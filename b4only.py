from report_utils import read_rows, print_rows

rows = read_rows("Blocks.csv")
print_rows([
    r for r in rows
    if "4" in r[1] or "block 4" in r[1].lower()
])