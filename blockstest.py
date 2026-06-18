import csv

with open("Blocks.csv", encoding="utf-8-sig", newline="") as f:
    reader = csv.reader(f)
    for row in reader:
        if "xxx" in row[2].lower() or "planned" in ",".join(row).lower():
            print(row)