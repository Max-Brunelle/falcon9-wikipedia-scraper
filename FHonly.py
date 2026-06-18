from report_utils import read_rows, print_rows

rows = read_rows("Blocks.csv")
print_rows([r for r in rows if r[3] == "FH"])