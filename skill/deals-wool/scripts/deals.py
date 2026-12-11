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
  python3 deals.py prune --keep-days 3            # 清掉 reports/ 里超过 3 天的图与页
  python3 deals.py export --city 吴忠 --out d.json  # 整库导出（两端同步用）
  python3 deals.py import --city 吴忠 --from d.json --mode replace
  python3 deals.py caption-gate --items cap.json  # 达人视频文案达标判定
  python3 deals.py add --city 银川 --items one.json   # 手动加单（刷到的券直接入库）

每个城市一套库和种子：data/deals-<slug>.db、seeds/deals_seed_<slug>_<date>.json，
互不共享基线，"新增/变动"只在同一城市内有意义。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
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
    pnote = store.price_note(r)
    if pnote:
        price += f"（{pnote}）"
    disc = f" {r['discount']}" if r["discount"] else ""
    tag = {"new": "新增", "changed": "变动", "changed_up": "涨价", "changed_down": "降价",
           "changed_same": "内容更新", "unchanged": "既定", "cold": "基线"}.get(r.get("rank_label", ""), "")
    extra = "".join(f"〔{x}〕" for x in (store.presence_note(r), store.expiry_note(r)) if x)
    delta = f"｜{r['delta']}" if r.get("delta") and r.get("rank") == 1 else ""
    rv = store.review_note(r)
    tail = f"｜{rv}" if rv else ""
    return f"[{tag}] {r['poi_name']}{extra}｜{r['product']}｜{price}{disc}｜{r['address']}{delta}{tail}"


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
    # 其余按品类桶轮转取：先把每个桶最便宜的一条放进去，再按桶补齐，
    # 免得 12 条配额全被吃喝占满、洗浴洗车一条都看不见。桶内已按到手价升序。
    all_rows = [dict(r) for r in conn.execute("SELECT * FROM items WHERE status='active'")]
    city = store.get_city(conn)
    goods = [r for r in all_rows if not store.is_voucher(r) and not store.is_bait(r, city)]
    buckets = store.group_buckets(goods)
    order = list(buckets.keys())
    idx = {b: 0 for b in order}
    while len(picks) < n and order:
        added = False
        for b in order:
            if len(picks) >= n:
                break
            items = buckets[b]
            i = idx[b]
            while i < len(items) and items[i]["id"] in seen:
                i += 1
            if i < len(items):
                picks.append(items[i]); seen.add(items[i]["id"]); added = True
                i += 1
            idx[b] = i
        if not added:
            break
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
    # 长图必须全展开：折叠状态截出来只有一排标题
    html_text = store.share_html(cc, note=note, expand_all=True)
    cc.close()
    os.remove(db)
    out = os.path.join(REPORT_DIR, f".compact-{store.city_slug(store.get_city(conn))}.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html_text)
    return out, len(ids), total


def prune_reports(keep_days: int = 3) -> dict:
    """删掉 reports/ 里超过 keep_days 天的图、页、日报；当天和近几天的一律留着。"""
    if not os.path.isdir(REPORT_DIR):
        return {"removed": 0, "kept": 0, "dir": REPORT_DIR}
    cutoff = time.time() - max(1, keep_days) * 86400
    removed, kept = [], 0
    for name in sorted(os.listdir(REPORT_DIR)):
        p = os.path.join(REPORT_DIR, name)
        if not os.path.isfile(p) or not name.lower().endswith((".png", ".html", ".md")):
            continue
        if os.path.getmtime(p) < cutoff:
            try:
                os.remove(p)
                removed.append(name)
            except OSError:
                pass
        else:
            kept += 1
    return {"removed": len(removed), "kept": kept, "dir": REPORT_DIR, "files": removed}


DUMP_FORMAT = "deals-wool/1"
DUMP_TABLES = ("items", "seeds", "seed_items", "runs", "meta", "price_history", "presence",
               "change_log")


def dump_db(conn, city: str) -> dict:
    """整库导出成一个 JSON（含 items/seeds/seed_items/runs/meta/price_history），给两端同步用。"""
    tables = {}
    for t in DUMP_TABLES:
        try:
            tables[t] = [dict(r) for r in conn.execute(f"SELECT * FROM {t}")]
        except Exception:
            tables[t] = []
    return {
        "format": DUMP_FORMAT,
        "city": city,
        "exported_at": store.now_iso(),
        "tables": tables,
    }


def restore_db(db: str, city: str, data: dict, mode: str = "replace",
               keep_empty: bool = True) -> dict:
    """把导出的 JSON 灌回库。replace=先备份再整库重建；merge=按主键覆盖合并。

    keep_empty：源导出文件里某张表是空的、而目标库这张表有数据时，保留目标库的数据。
    起因：云端 price_history 长期为 0 行，而电脑端有回填历史，直接 replace 会把 110 行清零。
    要真正清空某表，显式传 --no-keep-empty。
    """
    if not str(data.get("format", "")).startswith("deals-wool/"):
        raise SystemExit("不是 deals-wool 的导出文件（format 不匹配）")
    tables = data.get("tables") or {}
    old = {}
    if mode == "replace" and keep_empty and os.path.exists(db):
        try:
            c0 = store.connect(db)
            for t in DUMP_TABLES:
                try:
                    old[t] = [dict(r) for r in c0.execute(f"SELECT * FROM {t}")]
                except Exception:
                    old[t] = []
            c0.close()
        except Exception:
            old = {}
    backup = ""
    if mode == "replace" and os.path.exists(db):
        backup = db + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copyfile(db, backup)
        for suffix in ("-wal", "-shm"):
            if os.path.exists(db + suffix):
                os.remove(db + suffix)
        os.remove(db)
    conn = store.connect(db)
    store.set_city(conn, city)
    counts = {}
    kept = []
    for t in DUMP_TABLES:
        rows = tables.get(t) or []
        if not rows and old.get(t):
            rows = old[t]
            kept.append(t)
        if not rows:
            counts[t] = 0
            continue
        cols = [c["name"] for c in conn.execute(f"PRAGMA table_info({t})")]
        sql = (f"INSERT OR REPLACE INTO {t} ({','.join(cols)}) "
               f"VALUES ({','.join('?' * len(cols))})")
        conn.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])
        counts[t] = len(rows)
    conn.commit()
    conn.close()
    return {"db": db, "mode": mode, "backup": backup, "counts": counts,
            "kept_from_target": kept}


CAPTION_MIN_CHARS = 120
CAPTION_BAD = ("踩雷", "避雷", "翻车", "差评", "千万别", "坑人", "难吃", "态度差", "别去")
CAPTION_PRICE = re.compile(r"(¥\s*\d+|\d+(?:\.\d+)?\s*元|半价|\d+(?:\.\d+)?\s*折|立减\s*\d+|买一送一)")
CAPTION_TERM = re.compile(r"(有效|截至|截止|限时|\d{1,2}\s*月\s*\d{1,2}\s*[日号]|团购|到店|核销|领取|下单|链接|团券)")
CAPTION_PLACE = re.compile(r"(店|门店|商场|广场|街|路|巷|大厦|中心|万达|华联|新百|宁阳|王府井|步行街|美食城)")
CAPTION_TAG = re.compile(r"#[^\s#]+")


def caption_gate(rec: dict) -> dict:
    """达人视频文案是否达标入库。返回 {ok, reasons, fields}，判定口径写死在 SKILL.md。"""
    text = _s_caption(rec.get("caption") or rec.get("text") or "")
    body = CAPTION_TAG.sub(" ", text)
    body = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", " ", body)
    body = re.sub(r"\s+", " ", body).strip()
    reasons, bad = [], []
    if len(body) < CAPTION_MIN_CHARS:
        bad.append(f"正文 {len(body)} 字，不足 {CAPTION_MIN_CHARS} 字")
    if not CAPTION_PRICE.search(body):
        bad.append("没有明确价格（几元/几折/立减）")
    if not CAPTION_PLACE.search(body):
        bad.append("没有可定位门店或商圈")
    if not CAPTION_TERM.search(body):
        bad.append("没有有效期或购买渠道")
    neg = [w for w in CAPTION_BAD if w in body]
    if neg:
        bad.append("文案含负面事实：" + "、".join(neg))
    if bad:
        reasons = bad
    else:
        prices = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*元", body)]
        reasons = [f"正文 {len(body)} 字", "含价格", "含门店", "含期限/渠道"]
        rec["price"] = min(prices) if prices else rec.get("price")
    return {"ok": not bad, "reasons": reasons, "fields": {"chars": len(body)}}


def _s_caption(v) -> str:
    return "" if v is None else str(v).strip()


def doctor() -> dict:
    """开工自检：平台会把 /runtime/user_skills 与工作区 .user_skills 下的技能目录重铺成实体副本（旧快照），
    软链一被顶掉，早上 8 点任务就用旧脚本、旧库跑。这里检查入口是否仍指向仓内目录，
    被顶掉就先把旧副本改名备份、再重建软链；顺带核对两边 store.py 是否同一版本。
    Windows 端没有这套软链，直接跳过。"""
    import platform

    repo = os.path.realpath(SKILL_ROOT)
    out = {"platform": platform.system(), "repo": repo, "fixed": [], "ok": [], "skipped": [], "differ": []}
    if platform.system() == "Windows":
        out["skipped"].append("Windows 端不用软链，跳过")
        return out

    links = ["/runtime/user_skills/deals-wool",
             os.path.expanduser("~/.doubao/agent_mode/workspace/.user_skills/deals-wool")]
    for p in links:
        if not os.path.lexists(p):
            out["skipped"].append(f"{p} 不存在")
            continue
        if os.path.realpath(p) == repo:
            out["ok"].append(p)
            continue
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        backup = f"{p}.stale-{stamp}"
        os.rename(p, backup)
        os.symlink(repo, p)
        out["fixed"].append({"path": p, "backup": backup})

    mine = pathlib.Path(HERE, "store.py").read_bytes()
    for p in links:
        q = pathlib.Path(p, "scripts", "store.py")
        if q.exists() and q.read_bytes() != mine:
            out["differ"].append(str(q))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["init", "ingest", "validate", "list", "report", "status", "share", "shot",
                                    "cities", "prune", "export", "import", "caption-gate", "add", "geo", "targets",
                                    "doctor", "oil"])
    ap.add_argument("--posted92", type=float, default=None, help="oil：92# 挂牌价（元/升）")
    ap.add_argument("--posted95", type=float, default=None, help="oil：95# 挂牌价（元/升）")
    ap.add_argument("--posted-eff", default="", help="oil：挂牌价执行起始时间")
    ap.add_argument("--posted-src", default="", help="oil：挂牌价来源")
    ap.add_argument("--show", action="store_true", help="oil：只看今天那条")
    ap.add_argument("--city", default=store.DEFAULT_CITY)
    ap.add_argument("--items")
    ap.add_argument("--seed")
    ap.add_argument("--date")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--db", default=None)
    ap.add_argument("--compact", type=int, default=0, help="shot 时只渲染前 N 条精选（0=全量）")
    ap.add_argument("--keep-days", type=int, default=3, help="prune 保留天数（默认 3）")
    ap.add_argument("--out", default="", help="export 输出文件")
    ap.add_argument("--from", dest="src", default="", help="import 输入文件")
    ap.add_argument("--mode", choices=["replace", "merge"], default="replace")
    ap.add_argument("--no-keep-empty", dest="no_keep_empty", action="store_true",
                    help="import replace 时清空源里为空的表（默认保留目标库已有数据）")
    ap.add_argument("--gate", action="store_true", help="add 时强制过达人文案闸门（caption-gate）")
    ap.add_argument("--status", choices=["all", "built", "pending"], default="all")
    ap.add_argument("--province", default="", help="targets 按省过滤（写省名片段，如 河北）")
    ap.add_argument("--json", action="store_true", help="targets 输出 JSON")
    ap.add_argument("--carve", action="store_true",
                    help="县级区划单独建库（默认并入所属地级市，避免一堆空库）")
    ns = ap.parse_args()

    store.CARVE_DISTRICT = bool(ns.carve)

    city = store._city_clean(ns.city)
    slug = store.city_slug(city)

    if ns.cmd == "doctor":
        print(json.dumps(doctor(), ensure_ascii=False, indent=2))
        return

    if ns.cmd == "oil":
        prov = store.OIL_PROVINCE.get(city, "")
        if ns.posted92 is not None or ns.posted95 is not None:
            rec = store.oil_set_posted(prov, ns.posted92, ns.posted95, ns.posted_eff, ns.posted_src)
            print(json.dumps({"province": prov, "posted": rec}, ensure_ascii=False))
            if not ns.items and not ns.show:
                return
        posted = store.oil_posted(prov)
        if ns.items:
            if not posted.get("p92") and not posted.get("p95"):
                raise SystemExit("还没有挂牌价：先跑 oil --posted92 --posted95 --posted-eff <日期>")
            items = load_items(ns.items)
            res = store.oil_compute(items, posted)
            print(json.dumps({"candidates": res["candidates"], "best": res["best"]},
                             ensure_ascii=False, indent=1))
            if res["best"]["92"] or res["best"]["95"]:
                print(json.dumps(store.oil_save(city, posted, res, items), ensure_ascii=False))
            else:
                print("没有可折算的加油券，今天这一格不出现")
            return
        if ns.show:
            print(json.dumps(store.oil_today(city) or {"note": "今天没有油价行"}, ensure_ascii=False, indent=1))
            return
        print(json.dumps({"province": prov, "posted": posted}, ensure_ascii=False))
        return

    if ns.cmd == "prune":
        keep = int(os.environ.get("DEALS_KEEP_DAYS", ns.keep_days))
        print(json.dumps(prune_reports(keep), ensure_ascii=False))
        return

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

    if ns.cmd == "targets":
        # 375 个目标库台账：实体地级 + 直辖市整体 + 省直辖县级单位 + 历史已独立县级库。
        # 只报"该建哪些、建了哪些"，不预建空库（空库会把 cities/export 拖成噪音）。
        rs = store._regions()
        if not rs:
            raise SystemExit("没有 regions.db，先跑 tools/build_regions.py")
        by_code = {r["adcode"]: r for r in rs}
        direct = {"110000", "120000", "310000", "500000"}
        targets, seen = [], set()

        def add_target(r, why):
            slug_i = r.get("db_slug") or r.get("slug") or r["adcode"]
            if slug_i in seen:
                return
            seen.add(slug_i)
            p = by_code.get(r["parent"] or "")
            prov, cur = r["name"], r
            for _ in range(4):                      # 一律上溯到省级，方便按省统计
                if cur["level"] == 1:
                    break
                par = by_code.get(cur["parent"] or "")
                if not par:
                    break
                cur, prov = par, par["name"]
            db_i = os.path.join(DATA_DIR, f"deals-{slug_i}.db")
            item = {"name": r["name"], "adcode": r["adcode"], "slug": slug_i,
                    "province": prov,
                    "why": why, "exists": os.path.exists(db_i), "items": 0}
            if item["exists"]:
                c = store.connect(db_i)
                item["items"] = c.execute("SELECT COUNT(*) c FROM items").fetchone()["c"]
                c.close()
            targets.append(item)

        for r in rs:
            if r["level"] == 2 and r["formal"]:
                add_target(r, "地级")
            elif r["level"] == 1 and r["adcode"] in direct:
                add_target(r, "直辖市")
            elif r["level"] == 3 and r["formal"]:
                p = by_code.get(r["parent"] or "")
                if p and not p["formal"]:
                    g = by_code.get(p["parent"] or "")
                    # 直辖市的区/县并进整市，不算独立目标
                    if not (g and g["adcode"] in store.DIRECT_CITIES):
                        add_target(r, "省直辖县级")
        for nm in ("献县", "任丘", "泊头", "灵武", "津南区"):
            hit = store.region_lookup(nm)
            if hit:
                add_target(hit[0], "历史县级库")

        built = [t for t in targets if t["exists"]]
        pending = [t for t in targets if not t["exists"]]
        shown = targets
        if ns.status == "built":
            shown = built
        elif ns.status == "pending":
            shown = pending
        if ns.province:
            shown = [t for t in shown if ns.province in t["province"]]
        if ns.limit:
            shown = shown[: ns.limit]
        if ns.json:
            print(json.dumps({"total": len(targets), "built": len(built),
                              "pending": len(pending), "rows": shown},
                             ensure_ascii=False, indent=2))
            return
        print(f"目标 {len(targets)} · 已建 {len(built)} · 待建 {len(pending)}")
        if built:
            print("已建：" + "、".join(f"{t['name']} {t['items']}" for t in built))
        by_prov = {}
        for t in targets:
            d = by_prov.setdefault(t["province"], [0, 0])
            d[0] += 1
            if t["exists"]:
                d[1] += 1
        items = by_prov.items()
        if ns.province:
            items = [(k, v) for k, v in items if ns.province in k]
        print("按省（目标/已建）：" + "｜".join(f"{k} {v[0]}/{v[1]}" for k, v in items))
        for t in shown:
            mark = "已建" if t["exists"] else "待建"
            head = t["name"] if t["province"] == t["name"] else f"{t['province']} {t['name']}"
            print(f"  {head} {t['adcode']} {t['slug']} {mark}")
        return

    if ns.cmd == "geo":
        raw = "" if ns.city is None else str(ns.city).strip()
        hits = store.region_lookup(raw) or store.region_lookup(city)
        if not hits:
            raise SystemExit(
                f"基础单位里对不上：{city}。用全名带上级再试，如 徐州市鼓楼区，"
                f"或先跑 tools/build_regions.py 生成 regions.db")
        by_code = {r["adcode"]: r for r in store._regions()}
        rows = []
        for r in hits:
            p = by_code.get(r["parent"] or "")
            own = r.get("db_slug") or r.get("slug") or r["adcode"]
            merged = None
            if r["level"] == 3 and r.get("formal") and p and p.get("formal"):
                merged = p
            if len(hits) == 1:
                # 唯一命中：走 city_slug，尊重 CITY_SLUGS（献县→xianxian、灵武→lingwu）与 --carve
                slug_i = store.city_slug(r["name"])
            else:
                slug_i = own if (store.CARVE_DISTRICT or not merged) else (
                    merged.get("db_slug") or merged.get("slug") or merged["adcode"])
            db_i = os.path.join(DATA_DIR, f"deals-{slug_i}.db")
            item = {
                "name": r["name"],
                "adcode": r["adcode"],
                "level": {1: "省", 2: "地", 3: "县"}.get(r["level"], r["level"]),
                "kind": r["kind"],
                "formal": bool(r["formal"]),
                "parent": (p["name"] if p else ""),
                "slug": slug_i,
                "db": os.path.basename(db_i),
                "exists": os.path.exists(db_i),
                "carved_slug": own,
                "merged_into": (merged["name"] if merged and not store.CARVE_DISTRICT else ""),
            }
            if os.path.exists(db_i):
                c = store.connect(db_i)
                item["items"] = c.execute("SELECT COUNT(*) c FROM items").fetchone()["c"]
                c.close()
            rows.append(item)
        print(json.dumps(rows if len(rows) > 1 else rows[0], ensure_ascii=False, indent=2))
        return

    if ns.cmd == "export":
        db_in = ns.db or db_path_for(city)
        if not os.path.exists(db_in):
            raise SystemExit(f"没有这个库：{db_in}")
        conn_in = store.connect(db_in)
        data = dump_db(conn_in, store.get_city(conn_in))
        conn_in.close()
        out = ns.out or os.path.join(REPORT_DIR, f"dump-{slug}-{store.today().isoformat()}.json")
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        sizes = {t: len(data["tables"][t]) for t in DUMP_TABLES}
        print(json.dumps({"exported": out, "city": data["city"], "counts": sizes}, ensure_ascii=False))
        return

    if ns.cmd == "import":
        if not ns.src:
            raise SystemExit("需要 --from 导出文件")
        with open(ns.src, encoding="utf-8") as f:
            data = json.load(f)
        res = restore_db(ns.db or db_path_for(city), city, data, ns.mode,
                         keep_empty=not ns.no_keep_empty)
        print(json.dumps(res, ensure_ascii=False))
        return

    if ns.cmd == "caption-gate":
        if not ns.items:
            raise SystemExit("需要 --items 达人视频文案 JSON")
        recs = load_items(ns.items)
        passed, failed = [], []
        for rec in recs:
            g = caption_gate(rec)
            row = {"account": rec.get("account", ""), "video_url": rec.get("video_url", ""),
                   "ok": g["ok"], "reasons": g["reasons"]}
            if g["ok"]:
                row["price"] = rec.get("price")
                passed.append(row)
            else:
                failed.append(row)
        print(json.dumps({"total": len(recs), "passed": len(passed), "failed": len(failed),
                          "pass": passed, "fail": failed}, ensure_ascii=False, indent=1))
        return

    ref = datetime.strptime(ns.date, "%Y-%m-%d").date() if ns.date else store.today()
    db = ns.db or db_path_for(city)
    conn = store.connect(db)
    store.set_city(conn, city)

    if ns.cmd == "add":
        if not ns.items:
            raise SystemExit("需要 --items 待加条目 JSON（单条对象或 items 数组）")
        recs = load_items(ns.items)
        ok, bad = [], []
        for rec in recs:
            rec = dict(rec)
            if not _s_caption(rec.get("poi_name")) or not _s_caption(rec.get("product")):
                bad.append({"poi_name": _s_caption(rec.get("poi_name")), "reason": "缺门店名或套餐名"})
                continue
            if ns.gate:
                g = caption_gate(rec)
                if not g["ok"]:
                    bad.append({"poi_name": _s_caption(rec.get("poi_name")),
                                "reason": "；".join(g["reasons"])})
                    continue
            src = []
            if _s_caption(rec.get("account")):
                src.append("达人 @" + _s_caption(rec["account"]).lstrip("@"))
            if _s_caption(rec.get("video_url")):
                src.append(_s_caption(rec["video_url"]))
            note = "手动加单" + (" · " + " ".join(src) if src else "")
            if _s_caption(rec.get("note")):
                note += "；" + _s_caption(rec["note"])
            rec["note"] = note
            rec.setdefault("city", city)
            ok.append(rec)
        rows = store.add_items(conn, ok, rank=0, ref_day=ref) if ok else []
        for r in rows:
            r["rank_label"] = "new"
            print(fmt_row(r))
            if r["status"] != "active":
                print(f"    状态 {r['status']}：{r['status_reason']}")
        # 只有跑在本城正式库上才重写当日日报；--db 指到别处（临时库、备份）时不碰正式产物
        path = ""
        if os.path.abspath(db) == os.path.abspath(db_path_for(city)):
            os.makedirs(REPORT_DIR, exist_ok=True)
            path = os.path.join(REPORT_DIR, f"deals-{slug}-{ref.isoformat()}.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write(store.report_markdown(conn))
        print(json.dumps({"city": city, "added": len(rows), "skipped": len(bad),
                          "skipped_detail": bad, "report": path}, ensure_ascii=False))
        return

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
                f.write(store.share_html(conn))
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
                # 顺手清掉超期的图/页，跑一次任务就等于做一次清理
                keep = int(os.environ.get("DEALS_KEEP_DAYS", ns.keep_days))
                pr = prune_reports(keep)
                print(f"清理 reports/ 保留 {keep} 天：删 {pr['removed']} 个，留 {pr['kept']} 个")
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
