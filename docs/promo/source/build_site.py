"""紹介ページ（docs/promo/index.html）を組み立てる。

site.html に見本の数字、表紙の絵、動画を差し込み、1つのファイルで完結させる。
表紙の絵と動画は render.mjs で先に作っておく。

    python -X utf8 docs/promo/source/build_site.py
"""

from __future__ import annotations

import base64
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from sample import sample_reports

HERE = Path(__file__).resolve().parent
PROMO = HERE.parent


def page_data(reports: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """ページの部品が使う分だけを抜き出す。"""
    day = reports["24h"]
    series = {tool["id"]: tool["series"] for tool in day["tools"]}
    hours = []
    for i, slot in enumerate(day["times"]):
        start = datetime.fromisoformat(slot["start"])
        hours.append({"day": f"{start.month}月{start.day}日", "at": f"{start.hour}時",
                      "claude": series["claude-code"][i], "codex": series["codex"][i]})
    terms = []
    for period in ("24h", "7d", "30d", "all"):
        report = reports[period]
        start = datetime.fromisoformat(report["times"][0]["start"])
        hour = f" {start.hour}時" if report["unit"] == "hour" else ""
        terms.append({"from": f"{start.month}月{start.day}日{hour}",
                      "tokens": report["totals"]["tokens"],
                      "sessions": report["totals"]["sessions"],
                      "cost": f"{report['totals']['cost_usd']:,.2f}"})
    return {"models": [[m["model"], m["tokens"]] for m in day["models"]],
            "hours": hours, "terms": terms}


def embed(kind: str, path: Path) -> str:
    return f"data:{kind};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def main() -> None:
    page = (HERE / "site.html").read_text(encoding="utf-8")
    data = json.dumps(page_data(sample_reports()), ensure_ascii=False, separators=(",", ":"))
    for mark, value in {
        "{{data}}": data.replace("</", "<\\/"),
        "{{poster}}": embed("image/jpeg", HERE / "poster.jpg"),
        "{{video}}": embed("video/mp4", PROMO / "tokenusage-promo.mp4"),
    }.items():
        if page.count(mark) != 1:
            raise SystemExit(f"site.html の {mark} が1つではありません")
        page = page.replace(mark, value)
    target = PROMO / "index.html"
    target.write_text(page, encoding="utf-8", newline="\n")
    print(f"{target} {target.stat().st_size:,} バイト")


if __name__ == "__main__":
    main()
