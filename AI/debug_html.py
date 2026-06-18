# debug_html.py
import requests
from bs4 import BeautifulSoup

URL = "https://en.wikipedia.org/wiki/List_of_Falcon_9_first-stage_boosters"
headers = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

resp = requests.get(URL, headers=headers, timeout=30)
soup = BeautifulSoup(resp.text, "html.parser")

# 1. Show raw repr of every h3 tag so we see hidden chars
print("=== RAW H3 REPR ===")
for tag in soup.find_all("h3"):
    print(repr(str(tag)))
    print()

# 2. Show mw-parser-output children types
print("=== MW-PARSER-OUTPUT CHILDREN (first 60) ===")
content = soup.find("div", class_="mw-parser-output")
if content:
    for i, child in enumerate(content.children):
        if hasattr(child, "name") and child.name:
            print(f"[{i}] {child.name} | class={child.get('class')} | id={child.get('id')} | text={repr(child.get_text().strip()[:60])}")
        if i > 60:
            break
else:
    print("mw-parser-output NOT FOUND")