"""Rebuild page/index.html from page/template.html and backtest/backtest.json.

    python3 backtest/backtest.py
    python3 build_page.py            # writes page/index.html
    python3 build_page.py --check    # exit 1 if page/index.html is out of date
"""
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
bt = json.loads((root / "backtest" / "backtest.json").read_text())
data = json.dumps(bt, separators=(",", ":")).replace("<", "\\u003c")
html = (root / "page" / "template.html").read_text().replace("__BT__", data)
target = root / "page" / "index.html"
if "--check" in sys.argv:
    if target.read_text() != html:
        print("page/index.html is out of date: run python3 build_page.py")
        sys.exit(1)
    print("page/index.html is up to date")
else:
    target.write_text(html)
    print(f"page/index.html written ({len(html):,} bytes)")
