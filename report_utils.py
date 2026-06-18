import csv

def read_rows(filename):
    try:
        with open(filename, newline="", encoding="utf-8-sig") as f:
            return list(csv.reader(f))
    except:
        with open(filename, newline="", encoding="utf-16") as f:
            return list(csv.reader(f))

def print_rows(rows):
    for row in rows:
        print(",".join(row))

def safe_int(value):
    try:
        return int(str(value).strip())
    except:
        return 0