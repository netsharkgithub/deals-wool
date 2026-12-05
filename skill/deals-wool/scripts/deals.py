#!/usr/bin/env python3
"""deals-wool 技能命令行入口（多城市）。

  python3 deals.py init --city 银川              # 用该城最新种子建基线
  python3 deals.py ingest --city 吴忠 --items d.json
  python3 deals.py validate --city 吴忠
  python3 deals.py list --city 吴忠 --limit 10
  python3 deals.py report --city 吴忠
  python3 deals.py share --city 吴忠
  python3 deals.py shot --city 吴忠                 # 把分享页渲成一张长图 PNG
  python3 deals.py status --city 吴忠
  python3 deals.py cities                        # 看有哪些城的库

每个城市一套库和种子：data/deals-<slug>.db、seeds/deals_seed_<slug>_<date>.json，
互不共享基线，"新增/变动"只在同一城市内有意义。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import pathlib
import shutil
import subprocess
import sys
from datetime import datetime

LIMIT_H = 5900  # 客户端单边上限 6000px，留一点余量

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import store  # noqa: E402

SKILL_ROOT = os.path.dirname(HERE)
DATA_DIR = os.path.join(SKILL_ROOT, "data")
SEED_DIR = os.path.join(SKILL_ROOT, "seeds")
REPORT_DIR = os.path.join(SKILL_ROOT, "reports")


def db_path_for(city: str) -> str:
    slug = store.city_slug(city)
    env = os.environ.get("DEALS_DB")
    if env:
        return env
    return os.path.join(DATA_DIR, f"deals-{slug}.db")


def load_items(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data["items"] if isinstance(data, dict) else data


def latest_seed(city: str) -> str:
    slug = store.city_slug(city)
    prefix = f"deals_seed_{slug}_"
    os.makedirs(SEED_DIR, exist_ok=True)
    files = sorted(f for f in os.listdir(SEED_DIR) if f.startswith(prefix) and f.endswith(".json"))
    if not files:
        raise SystemExit(f"seeds/ 下没有 {city} 的种子（应为 {prefix}<日期>.json）")
    return os.path.join(SEED_DIR, files[-1])


def fmt_row(r: dict) -> str:
    price = f"{r['price']:g}元" if r["price"] is not None else "—"
    disc = f" {r['discount']}" if r["discount"] else ""
    tag = {"new": "新增", "changed": "变动", "changed_up": "涨价",
           "unchanged": "既定", "cold": "基线"}.get(r["rank_label"], "")
    return f"[{tag}] {r['poi_name']}｜{r['product']}｜{price}{disc}｜{r['address']}"


def find_chrome() -> str | None:
    """按平台找可用的 Chromium 系浏览器；Windows 上 which 找不到，走固定路径兜底。"""
    env = os.environ.get("DEALS_CHROME")
    if env and os.path.exists(env):
        return env
    for c in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome"):
        w = shutil.which(c)
        if w:
            return w
    cands: list[str] = []
    if os.name == "nt":
        cands += [
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\chrome\chrome.exe"),
            r"D:\Program\Chrome\chrome.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
        cands += sorted(glob.glob(os.path.expandvars(
            r"%LOCALAPPDATA%\ms-playwright\chromium-*\chrome-win64\chrome.exe")), reverse=True)
        cands += sorted(glob.glob(r"C:\Program Files (x86)\Microsoft\EdgeCore\*\msedge.exe"),
                        reverse=True)
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


def shot_long(html_path: str, png_path: str, width: int = 760, draft_h: int = 9000) -> str:
    """用无头 Chromium 把分享页渲成一张整页长图，并裁掉底部空白。"""
    chrome = find_chrome()
    if not chrome:
        raise SystemExit("没找到 Chromium/Chrome/Edge，无法出图（可用 DEALS_CHROME 指定路径）")
    raw = png_path + ".raw.png"
    cmd = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
           "--force-dark-mode", "--force-device-scale-factor=2",
           f"--window-size={width},{draft_h}",
           f"--screenshot={raw}", pathlib.Path(html_path).resolve().as_uri()]
    subprocess.run(cmd, capture_output=True, timeout=120)
    if not os.path.exists(raw):
        raise SystemExit("渲染失败，没有产出图片")
    try:
        from PIL import Image
    except ImportError:
        os.replace(raw, png_path)
        return png_path
    im = Image.open(raw).convert("RGB")
    bg = im.getpixel((5, 5))
    h = im.size[1]
    bottom = h
    for y in range(h - 1, 0, -20):
        row = im.crop((0, y, im.size[0], y + 1)).getcolors(maxcolors=4096)
        if row and len(row) == 1 and row[0][1] == bg:
            bottom = y
        else:
            break
    # 留一点底部留白
    bottom = min(h, bottom + 40)
    cropped = im.crop((0, 0, im.size[0], max(200, bottom)))
    # 顶部留白：刘海屏/状态栏压在标题上，留 60 CSS px（2 倍图 120px）
    top_pad = 120
    canvas = Image.new("RGB", (cropped.size[0], cropped.size[1] + top_pad), bg)
    canvas.paste(cropped, (0, top_pad))
    canvas.save(png_path, optimize=True)
    os.remove(raw)
    # 客户端硬限制：单边 6000px 以上会被当白图吞掉，超了就等比压到 5900
    if canvas.size[1] > LIMIT_H:
        im2 = canvas.resize((int(canvas.size[0] * LIMIT_H / canvas.size[1]), LIMIT_H),
                            Image.LANCZOS)
        im2.save(png_path, optimize=True)
        canvas = im2
    return png_path


def compact_html(conn: sqlite3.Connection, n: int) -> tuple[str, int, int]:
    """把库裁成 n 条精选，返回 (html, 保留条数, 全量有效条数)。"""
    total = conn.execute("SELECT COUNT(*) c FROM items WHERE status='active'").fetchone()["c"]
    bait = [dict(r) for r in conn.execute(
        "SELECT * FROM items WHERE status='active' ORDER BY price ASC")]
    bait = [r for r in bait if store.is_bait(r, store.get_city(conn))]
    picks, seen = [], set()
    # 引流价只取最狠的前 4 条，别把整张图占满
    for r in bait[:4]:
        if r["id"] not in seen:
            picks.append(r); seen.add(r["id"])
    # 今日新增优先，其次变价、常驻
    for rank in (0, 1, 2):
        if len(picks) >= n:
            break
        for r in conn.execute(
                "SELECT * FROM items WHERE status='active' AND rank=? ORDER BY price ASC", (rank,)):
            r = dict(r)
            if len(picks) >= n:
                break
            if r["id"] not in seen:
                picks.append(r); seen.add(r["id"])
    picks = picks[:n]
    db = os.path.join(DATA_DIR, f".tmp-compact-{store.city_slug(store.get_city(conn))}.db")
    if os.path.exists(db):
        os.remove(db)
    shutil.copyfile(conn.execute("PRAGMA database_list").fetchone()["file"], db)
    cc = store.connect(db)
    ids = [r["id"] for r in picks]
    cc.execute("DELETE FROM items WHERE status!='active'")
    cc.execute("DELETE FROM items WHERE status='active' AND id NOT IN (%s)"
               % ",".join("?" * len(ids)), ids)
    cc.commit()
    note = f"精选 {len(ids)} 条 · 全量 {total} 条见页面"
    html_text = store.share_html(cc, note=note)
    cc.close()
    os.remove(db)
    out = os.path.join(REPORT_DIR, f".compact-{store.city_slug(store.get_city(conn))}.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html_text)
    return out, len(ids), total


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["init", "ingest", "validate", "list", "report", "status", "share", "shot", "cities"])
    ap.add_argument("--city", default=store.DEFAULT_CITY)
    ap.add_argument("--items")
    ap.add_argument("--seed")
    ap.add_argument("--date")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--db", default=None)
    ap.add_argument("--png-url", default="")
    ap.add_argument("--compact", type=int, default=0, help="shot 时只渲染前 N 条精选（0=全量）")
    ns = ap.parse_args()

    city = store._city_clean(ns.city)
    slug = store.city_slug(city)

    if ns.cmd == "cities":
        os.makedirs(DATA_DIR, exist_ok=True)
        rows = []
        for f in sorted(os.listdir(DATA_DIR)):
            if not (f.startswith("deals-") and f.endswith(".db")):
                continue
            p = os.path.join(DATA_DIR, f)
            c = store.connect(p)
            rows.append({
                "city": store.get_city(c),
                "db": f,
                "items": c.execute("SELECT COUNT(*) c FROM items").fetchone()["c"],
                "active": c.execute("SELECT COUNT(*) c FROM items WHERE status='active'").fetchone()["c"],
                "blocked": c.execute("SELECT COUNT(*) c FROM items WHERE status='blocked'").fetchone()["c"],
                "seeds": c.execute("SELECT COUNT(*) c FROM seeds").fetchone()["c"],
            })
            c.close()
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return

    ref = datetime.strptime(ns.date, "%Y-%m-%d").date() if ns.date else store.today()
    db = ns.db or db_path_for(city)
    conn = store.connect(db)
    store.set_city(conn, city)

    if ns.cmd == "init":
        seed_file = ns.seed or latest_seed(city)
        s = store.seed(conn, load_items(seed_file), os.path.basename(seed_file))
        print(json.dumps({"city": city, "db": db, "seeded": s}, ensure_ascii=False))
        return

    if ns.cmd == "ingest":
        if not ns.items:
            raise SystemExit("需要 --items 当日 JSON")
        res = store.ingest(conn, load_items(ns.items), ref)
        stats = res["stats"]
        print(f"城市 {city}｜统计 ", json.dumps(stats, ensure_ascii=False))
        if stats.get("baseline"):
            print(f"首次采集，{stats['baseline']} 条记为基线（不标新增）")
        for r in res["items"][: ns.limit]:
            print(fmt_row(r))
        if res["pending"]:
            print("未生效 " + "、".join(f"{p['poi_name']}({p['valid_from']}起)" for p in res["pending"]))
        if res["removed"]:
            print("已剔除过期 " + "、".join(f"{p['poi_name']}({p['reason']})" for p in res["removed"]))
        if res["blocked"]:
            print("负面剔除 " + "、".join(f"{p['poi_name']}({p['status_reason']})" for p in res["blocked"]))
        os.makedirs(REPORT_DIR, exist_ok=True)
        path = os.path.join(REPORT_DIR, f"deals-{slug}-{ref.isoformat()}.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(store.report_markdown(conn))
        print("日报 " + path)
        return

    if ns.cmd == "validate":
        print(json.dumps(store.validate_all(conn, ref), ensure_ascii=False)[:400])
        return

    if ns.cmd == "list":
        data = store.list_active(conn, ns.limit, include_pending=True)
        for r in data["items"]:
            print(fmt_row(r))
        if data.get("pending"):
            print("未生效 " + "、".join(f"{p['poi_name']}({p['valid_from']}起)" for p in data["pending"]))
        return

    if ns.cmd in ("share", "report", "shot"):
        os.makedirs(REPORT_DIR, exist_ok=True)
        if ns.cmd in ("share", "shot"):
            path = os.path.join(REPORT_DIR, f"share-{slug}-{ref.isoformat()}.html")
            with open(path, "w", encoding="utf-8") as f:
                f.write(store.share_html(conn, png_url=ns.png_url))
            print("分享页 " + path)
            if ns.cmd == "shot":
                # 出图时隐掉顶栏按钮，静态图里不该出现可点的东西
                src = path
                draft = 9000
                if ns.compact:
                    src, kept, total = compact_html(conn, ns.compact)
                    draft = max(2400, min(9000, 260 + 210 * kept))
                    print(f"精编 {kept}/{total} 条")
                shot_src = src + ".shot.html"
                with open(src, encoding="utf-8") as f:
                    body = f.read()
                with open(shot_src, "w", encoding="utf-8") as f:
                    f.write(body.replace("</head>", "<style>.topbar{display:none}</style></head>", 1))
                png = os.path.join(REPORT_DIR, f"share-{slug}-{ref.isoformat()}.png")
                try:
                    print("长图 " + shot_long(shot_src, png, draft_h=draft))
                finally:
                    for f2 in (shot_src,):
                        if os.path.exists(f2):
                            os.remove(f2)
                    if ns.compact and os.path.exists(src):
                        os.remove(src)
            return
        path = os.path.join(REPORT_DIR, f"deals-{slug}-{ref.isoformat()}.md")
        text = store.report_markdown(conn)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print("日报 " + path)
        print(text[:1200])
        return

    if ns.cmd == "status":
        rows = {
            "city": city,
            "db": db,
            "items": conn.execute("SELECT COUNT(*) c FROM items").fetchone()["c"],
            "active": conn.execute("SELECT COUNT(*) c FROM items WHERE status='active'").fetchone()["c"],
            "pending": conn.execute("SELECT COUNT(*) c FROM items WHERE status='pending'").fetchone()["c"],
            "blocked": conn.execute("SELECT COUNT(*) c FROM items WHERE status='blocked'").fetchone()["c"],
            "seed": conn.execute("SELECT COUNT(*) c FROM seed_items").fetchone()["c"],
            "runs": conn.execute("SELECT COUNT(*) c FROM runs").fetchone()["c"],
            "last_seed_at": (conn.execute("SELECT seeded_at FROM seeds ORDER BY seeded_at DESC LIMIT 1").fetchone() or {})["seeded_at"]
            if conn.execute("SELECT COUNT(*) c FROM seeds").fetchone()["c"] else None,
        }
        print(json.dumps(rows, ensure_ascii=False))
        return


if __name__ == "__main__":
    main()
