"""Rebuild page/index.html from page/template.html and backtest/backtest.json.

    python3 backtest/backtest.py   # run from backtest/, writes backtest.json
    python3 build_page.py
"""
import json
from pathlib import Path

root = Path(__file__).parent
bt = json.loads((root / "backtest" / "backtest.json").read_text())
data = json.dumps(bt, separators=(",", ":")).replace("<", "\\u003c")
html = (root / "page" / "template.html").read_text().replace("__BT__", data)
(root / "page" / "index.html").write_text(html)
print(f"page/index.html written ({len(html):,} bytes)")
