from collections import defaultdict
from report_utils import read_rows, print_rows

rows = read_rows("Blocks.csv")

# Group full rows by flight_no, keeping only FH launches
groups = defaultdict(list)
for r in rows:
    if r[3] == "FH":
        groups[r[2]].append(r)

# Print all rows for each FH flight in sorted order, with a blank line between flights
first = True
for flight_no in sorted(groups):
    if not first:
        print()
    first = False
    print_rows(sorted(groups[flight_no], key=lambda r: r[0]))