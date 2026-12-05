#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全国补数据队列：把 374 套目标当成待办清单，一城一城推进。

用法（在仓根，解释器用 .venv）：
  python tools/scrape_queue.py seed                 # 从 targets 生成/补全队列
  python tools/scrape_queue.py next --limit 2       # 取下一批待跑城市（JSON）
  python tools/scrape_queue.py done --slug beijing --items 18 --blocked 2
  python tools/scrape_queue.py done --slug shizuishan --note "接口无本地团购，空城"
  python tools/scrape_queue.py status               # 汇总
  python tools/scrape_queue.py status --province 宁夏

状态文件 data/scrape_queue.json，不进仓（被 .gitignore 忽略的 data/ 下）。

状态机：pending → running → done / empty
  done  抓到过条目（items>0）
  empty 接口对该城没有返回本地团购（items=0，记为已跑，不再重试）

优先级：宁夏 → 京津冀(天津/河北/北京) → 甘肃/陕西/内蒙古 → 其余按 adcode 升序。
理由：使用者常住银川，先把他真会去的半径跑满。
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "skill", "deals-wool", "data")
QUEUE = os.path.join(DATA, "scrape_queue.json")
PY = sys.executable

PRIORITY = ["宁夏", "天津", "河北", "北京", "甘肃", "陕西", "内蒙古"]


def _load():
    if os.path.exists(QUEUE):
        with open(QUEUE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"updated": None, "cities": {}}


def _save(q):
    q["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    os.makedirs(DATA, exist_ok=True)
    tmp = QUEUE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False, indent=2)
    os.replace(tmp, QUEUE)


def _targets():
    """读 deals.py targets --json 的全量台账。"""
    out = subprocess.run(
        [PY, os.path.join(ROOT, "skill", "deals-wool", "scripts", "deals.py"),
         "targets", "--json", "--status", "all", "--limit", "0"],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)["rows"]


def _prio(row):
    prov = row.get("province", "")
    for i, p in enumerate(PRIORITY):
        if p in prov:
            return (i, row["adcode"])
    return (len(PRIORITY), row["adcode"])


def cmd_seed(args):
    q = _load()
    rows = _targets()
    added = 0
    for r in rows:
        slug = r["slug"]
        if slug in q["cities"]:
            # 已跑过的以队列里的状态为准，但同步最新条数
            q["cities"][slug]["items_now"] = r["items"]
            continue
        q["cities"][slug] = {
            "slug": slug,
            "name": r["name"], "adcode": r["adcode"], "province": r["province"],
            "why": r.get("why", ""),
            # 库里已经有条目 = 跑过了，直接记 done；条数为 0 的才算待跑
            "state": "done" if r["items"] > 0 else "pending",
            "items": r["items"], "blocked": 0, "tries": 0,
            "at": None, "note": "",
        }
        added += 1
    _save(q)
    print(f"队列 {len(q['cities'])} 套（本次新增 {added}）")


def cmd_next(args):
    q = _load()
    rows = sorted(_targets(), key=_prio)
    byslug = {r["slug"]: r for r in rows}
    pool = []
    for r in rows:
        c = q["cities"].get(r["slug"])
        if not c or c["state"] in ("done", "empty"):
            continue
        if args.province and args.province not in c["province"]:
            continue
        pool.append(c)
        if len(pool) >= args.limit:
            break
    if not pool:
        print(json.dumps({"left": 0, "cities": []}, ensure_ascii=False))
        return
    picked = []
    for c in pool:
        c["state"] = "running"
        c["tries"] = c.get("tries", 0) + 1
        c["at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        r = byslug.get(c["name"].replace("市", "")) or {}
        picked.append({
            "name": c["name"], "slug": c.get("slug", ""),
            "adcode": c["adcode"], "province": c["province"],
            "exists": r.get("exists", False), "items": r.get("items", 0),
        })
    _save(q)
    left = sum(1 for v in q["cities"].values() if v["state"] not in ("done", "empty"))
    print(json.dumps({"left": left, "cities": picked}, ensure_ascii=False, indent=2))


def _slug_of(q, c):
    for s, v in q["cities"].items():
        if v is c or (v["adcode"] == c["adcode"] and v["name"] == c["name"]):
            return s
    return ""


def cmd_done(args):
    q = _load()
    c = q["cities"].get(args.slug)
    if not c:
        print(f"没这个 slug：{args.slug}", file=sys.stderr)
        sys.exit(2)
    if args.items is None:
        c["state"] = "empty"
    else:
        c["state"] = "done" if args.items > 0 else "empty"
        c["items"] = args.items
        c["blocked"] = args.blocked or 0
    c["at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c["note"] = args.note or ""
    _save(q)
    print(json.dumps(c, ensure_ascii=False))


def cmd_status(args):
    q = _load()
    rows = _targets()
    byslug = {r["slug"]: r for r in rows}
    stats = {"pending": 0, "running": 0, "done": 0, "empty": 0}
    for slug, c in q["cities"].items():
        stats[c["state"]] = stats.get(c["state"], 0) + 1
    done_rows = [c for c in q["cities"].values() if c["state"] == "done"]
    empty_rows = [c for c in q["cities"].values() if c["state"] == "empty"]
    total_items = sum(c.get("items", 0) or 0 for c in done_rows)

    print(f"队列 {len(q['cities'])} · pending {stats['pending']} · running {stats['running']} "
          f"· done {stats['done']} · empty {stats['empty']}")
    print(f"已抓条目合计 {total_items} · 空城 {len(empty_rows)}")
    if args.province:
        sel = [c for c in q["cities"].values() if args.province in c["province"]]
        print(f"\n【{args.province}】{len(sel)} 套")
        for c in sorted(sel, key=lambda x: x["adcode"]):
            print(f"  {c['adcode']} {c['name']:<10} {c['state']:<8} items={c.get('items', 0)} "
                  f"blocked={c.get('blocked', 0)} {c.get('note', '')}")
        return
    if done_rows:
        print("\n最近 10 个跑完的：")
        for c in sorted(done_rows, key=lambda x: x.get("at") or "")[-10:]:
            print(f"  {c['adcode']} {c['name']:<10} items={c.get('items', 0)} "
                  f"blocked={c.get('blocked', 0)} {c.get('at', '')}")
    if empty_rows:
        print("\n空城 10 个：")
        for c in empty_rows[:10]:
            print(f"  {c['adcode']} {c['name']:<10} {c.get('note', '')}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed")
    p = sub.add_parser("next")
    p.add_argument("--limit", type=int, default=1)
    p.add_argument("--province", default="")
    p = sub.add_parser("done")
    p.add_argument("--slug", required=True)
    p.add_argument("--items", type=int, default=None)
    p.add_argument("--blocked", type=int, default=0)
    p.add_argument("--note", default="")
    p = sub.add_parser("status")
    p.add_argument("--province", default="")
    args = ap.parse_args()
    {"seed": cmd_seed, "next": cmd_next, "done": cmd_done, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    main()
