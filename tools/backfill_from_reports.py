#!/usr/bin/env python3
"""把历史日报（deals-<slug>-YYYY-MM-DD.md）回填成最小粒度的日明细。

补两样东西：
1) presence：那天这条在榜（出现在任何分组都算，含未生效、负面剔除）
2) price_history：那天页面上的价格，source='backfill'

口径（用户已定）：
- 补录的价不算正史，source 标 backfill，不参与"近 30 天最低 / 较上周涨跌"
- 历史页面里出现过、但现在库里没有的条目：按 poi+product 生成同一套 item id，
  以 status='archived' 建条目留档，不进今日推荐
- 页面没出现的那天就是没数据，不猜、不平移

用法：
  python tools/backfill_from_reports.py --db data/deals-yinchuan.db --city 银川 \
      --reports skill/deals-wool/reports/_history [--write]

不带 --write 只做 dry-run，打印对账清单。
"""
from __future__ import annotations

import argparse
import difflib
import glob
import json
import os
import re
import sqlite3
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skill", "deals-wool", "scripts"))
import store  # noqa: E402

PRICE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*元")
DISCOUNT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*折")
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
TAG_RE = re.compile(r"^【[^】]*】")
STRIP_RE = re.compile(r"[\s　*＊`]+")
RE_MARK = re.compile(r"剩\s*\d|起可用|负面|有效期|折")
PAREN = str.maketrans({"（": "(", "）": ")", "｜": "|", "，": ",", "、": ",", "：": ":"})


def norm(s: str) -> str:
    s = TAG_RE.sub("", (s or "").strip())
    return STRIP_RE.sub("", s.translate(PAREN)).lower()


def clean(s: str) -> str:
    s = (s or "").strip()
    while True:
        t = TAG_RE.sub("", s).strip()
        if t == s:
            break
        s = t
    return s.replace("**", "").strip()


def section_kind(head: str) -> str:
    if "未生效" in head:
        return "pending"
    if "负面" in head:
        return "blocked"
    if "快到期" in head:
        return "expiring"
    return "valid"


def parse_report(path: str) -> list[dict]:
    rows: list[dict] = []
    kind = "valid"
    for raw in open(path, encoding="utf-8"):
        line = raw.rstrip("\n")
        if line.startswith("## "):
            kind = section_kind(line)
            continue
        if not line.startswith("- ") or line.startswith("  - "):
            continue
        body = clean(line[2:])
        parts = [p for p in body.split("｜")]
        if len(parts) < 3:
            continue
        poi, product, third = clean(parts[0]), clean(parts[1]), clean(parts[2])
        # 价格可能不在第三段：12-06 起有「剩 N 天」，把价钱挤到第四段，所以全段扫
        price, price_at, addr = None, None, ""
        for idx, part in enumerate(parts[2:], start=2):
            if price is None and PRICE_RE.search(part):
                price, price_at = float(PRICE_RE.search(part).group(1)), idx
        if price_at is not None and price_at + 1 < len(parts):
            tail = clean(parts[price_at + 1])
            if not RE_MARK.search(tail):
                addr = tail
        dm = DISCOUNT_RE.search(" ".join(parts[2:]))
        rows.append({
            "kind": kind,
            "poi_name": poi,
            "product": product,
            "price": price,
            "discount": dm.group(1) + "折" if dm else "",
            "address": addr,
            "tail": third,
        })
    return rows


class Matcher:
    """按 (店名, 套餐) 对齐库里的条目；对不上的退回模糊匹配，再不行当孤儿。"""

    def __init__(self, conn: sqlite3.Connection, city: str):
        self.conn = conn
        self.items = list(conn.execute(
            "SELECT id, poi_name, product FROM items WHERE city=?", (city,)))
        self.exact = {(norm(i["poi_name"]), norm(i["product"])): i["id"] for i in self.items}
        self.fuzzy = [(norm(i["poi_name"]), norm(i["product"]), i["id"]) for i in self.items]

    def find(self, poi: str, product: str):
        k = (norm(poi), norm(product))
        if k in self.exact:
            return self.exact[k], "exact"
        # 同一家店、套餐名是库里名字的前缀/包含（"26元券" ⊂ "26元券|鸡蛋一盘"）
        best, score = None, 0.0
        for np, nq, iid in self.fuzzy:
            if np != k[0]:
                continue
            if k[1] and (k[1] in nq or nq in k[1]):
                return iid, "contains"
        for np, nq, iid in self.fuzzy:
            s = min(difflib.SequenceMatcher(None, k[0], np).ratio(),
                    difflib.SequenceMatcher(None, k[1], nq).ratio())
            if s > score:
                best, score = iid, s
        if best and score >= 0.90:
            return best, "fuzzy"
        # 店名完全对得上、且库里这家只有一个套餐：套餐写法有出入也认
        same_poi = [iid for np, nq, iid in self.fuzzy if np == k[0]]
        if len(same_poi) == 1:
            return same_poi[0], "poi-unique"
        return None, "none"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--city", default="银川")
    ap.add_argument("--reports", required=True)
    ap.add_argument("--write", action="store_true", help="真写库；不加以外只对账")
    a = ap.parse_args()

    conn = store.connect(a.db)
    matcher = Matcher(conn, a.city)
    slug = store.CITY_SLUGS.get(a.city, a.city)
    files = sorted(glob.glob(os.path.join(a.reports, f"deals-{slug}-????-??-??.md")))
    if not files:
        print(json.dumps({"error": "no report md found", "dir": a.reports}, ensure_ascii=False))
        return 2

    per_day, conflicts, orphans, unmatched = [], [], {}, []
    n_price = n_presence = 0
    for path in files:
        m = DATE_RE.search(os.path.basename(path))
        if not m:
            continue
        day = date.fromisoformat(m.group(1)).isoformat()
        rows = parse_report(path)
        day_stat = {"day": day, "rows": len(rows), "valid": 0, "pending": 0,
                    "blocked": 0, "with_price": 0, "matched": 0, "orphan": 0}
        for r in rows:
            day_stat["valid" if r["kind"] in ("valid", "expiring") else r["kind"]] += 1
            iid, how = matcher.find(r["poi_name"], r["product"])
            if not iid:
                iid = store.item_id_of({"poi_name": r["poi_name"], "product": r["product"]})
                orphans[iid] = r
                day_stat["orphan"] += 1
                if how == "none":
                    unmatched.append((r["poi_name"], r["product"]))
            else:
                day_stat["matched"] += 1
            r["item_id"] = iid
            if a.write:
                conn.execute("INSERT OR IGNORE INTO presence (item_id, day) VALUES (?,?)",
                             (iid, day))
            if r["kind"] in ("valid", "expiring") and r["price"] is not None:
                day_stat["with_price"] += 1
                seen = f"{day}T12:00:00+08:00"
                old = conn.execute(
                    "SELECT price, COALESCE(source,'ingest') s FROM price_history"
                    " WHERE item_id=? AND seen_at=?", (iid, seen)).fetchone()
                if old and abs((old["price"] or 0) - r["price"]) > 1e-6:
                    conflicts.append({"item": f"{r['poi_name']}｜{r['product']}",
                                      "day": day, "kept": old["price"], "ignored": r["price"]})
                if a.write and not old:
                    conn.execute(
                        "INSERT INTO price_history (item_id, seen_at, price, content_hash, source)"
                        " VALUES (?,?,?,?,?)",
                        (iid, seen, r["price"],
                         store.content_hash_of({"product": r["product"], "price": r["price"]}),
                         "backfill"))
                    n_price += 1
        per_day.append(day_stat)

    if a.write:
        for iid, r in orphans.items():
            conn.execute(
                "INSERT OR IGNORE INTO items (id, city, poi_name, address, product, price,"
                " discount, status, status_reason, rank, first_seen, last_seen, note)"
                " VALUES (?,?,?,?,?,?,?,'archived',?,0,?,?,?)",
                (iid, a.city, r["poi_name"], r["address"], r["product"], r["price"],
                 r["discount"], "历史日报补录：当日曾在榜，现已不在库（下架或改名）",
                 day, day, "补录自历史日报"))
        conn.commit()
        n_presence = conn.execute("SELECT COUNT(*) c FROM presence").fetchone()["c"]

    print(json.dumps({
        "db": os.path.abspath(a.db),
        "city": a.city,
        "mode": "write" if a.write else "dry-run",
        "files": len(per_day),
        "per_day": per_day,
        "orphan_items": len(orphans),
        "orphan_sample": [f"{r['poi_name']}｜{r['product']}" for r in list(orphans.values())[:5]],
        "price_rows_written": n_price,
        "presence_total": n_presence,
        "conflicts": len(conflicts),
        "conflict_sample": conflicts[:5],
        "weak_matches": len(unmatched),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
