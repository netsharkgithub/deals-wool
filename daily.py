#!/usr/bin/env python3
"""每日跑批：读当日 JSON → 与种子比对入库 → 生成 Markdown 日报。

用法
  python3 daily.py --items today.json                     # 当日抓取结果（默认银川）
  python3 daily.py --items wuzhong.json --city 吴忠        # 指定城市
  python3 daily.py --init --city 吴忠                      # 只用该城种子建基线
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import store  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", help="当日条目 JSON（可以是 {items:[...]} 或数组）")
    ap.add_argument("--init", action="store_true", help="用 seed/ 最新种子文件建基线")
    ap.add_argument("--date", help="判定基准日 YYYY-MM-DD，默认今天")
    ap.add_argument("--city", default=store.DEFAULT_CITY)
    ap.add_argument("--db", default="")
    ns = ap.parse_args()

    city = store._city_clean(ns.city)
    slug = store.city_slug(city)
    db = ns.db or os.path.join(HERE, "data", f"deals-{slug}.db")
    ref = datetime.strptime(ns.date, "%Y-%m-%d").date() if ns.date else store.today()
    conn = store.connect(db)
    store.set_city(conn, city)

    if ns.init:
        seed_dir = os.path.join(HERE, "seed")
        prefix = f"deals_seed_{slug}_"
        files = sorted(f for f in os.listdir(seed_dir) if f.startswith(prefix) and f.endswith(".json"))
        if not files:
            raise SystemExit(f"seed/ 下没有 {city} 的种子（应为 {prefix}<日期>.json）")
        with open(os.path.join(seed_dir, files[-1]), encoding="utf-8") as f:
            items = json.load(f)["items"]
        s = store.seed(conn, items, files[-1])
        print(json.dumps({"seeded": s}, ensure_ascii=False, indent=2))
        conn.close()
        return

    if not ns.items:
        ap.error("需要 --items 或 --init")
    with open(ns.items, encoding="utf-8") as f:
        payload = json.load(f)
    items = payload["items"] if isinstance(payload, dict) else payload

    res = store.ingest(conn, items, ref)
    report_dir = os.path.join(HERE, "reports")
    os.makedirs(report_dir, exist_ok=True)
    out = os.path.join(report_dir, f"deals-{slug}-{ref.isoformat()}.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write(store.report_markdown(conn))
    conn.close()

    summary = {
        "city": city,
        "run_id": res["run_id"],
        "stats": res["stats"],
        "first_three": [
            {"poi": i["poi_name"], "product": i["product"], "price": i["price"], "tag": i["rank_label"]}
            for i in res["items"][:3]
        ],
        "removed": [r["poi_name"] for r in res["removed"]],
        "report": out,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
