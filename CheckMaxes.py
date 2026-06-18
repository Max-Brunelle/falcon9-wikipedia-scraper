import csv

def safe_int(x):
    try:
        return int(str(x).strip())
    except:
        return 0

with open("Blocks.csv", encoding="utf-8-sig", newline="") as f:
    rows = list(csv.reader(f))

eligible = [r for r in rows if len(r) > 9 and r[1] in ("Block 4", "Block 5")]

max_turn = max(safe_int(r[7]) for r in eligible)
max_launch = max(safe_int(r[9]) for r in eligible)
min_positive_turn = min(safe_int(r[7]) for r in eligible if safe_int(r[7]) > 0)

print("MAX TURNAROUND:", max_turn)
print("MIN POSITIVE TURNAROUND:", min_positive_turn)
print("MAX TOTAL LAUNCHES:", max_launch)

print("\nROWS WITH MAX TURNAROUND:")
for r in eligible:
    if safe_int(r[7]) == max_turn:
        print(r)

print("\nROWS WITH MAX TOTAL LAUNCHES:")
for r in eligible:
    if safe_int(r[9]) == max_launch:
        print(r)

print("\nROWS WITH MIN POSITIVE TURNAROUND:")
for r in eligible:
    if safe_int(r[7]) == min_positive_turn:
        print(r)