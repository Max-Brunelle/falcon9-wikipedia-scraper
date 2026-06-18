import csv

values = set()

with open("Blocks.csv", newline="", encoding="utf-8-sig") as f:
    reader = csv.reader(f)
    for row in reader:
        if len(row) > 1:
            values.add(row[1])

for v in sorted(values):
    print(repr(v))