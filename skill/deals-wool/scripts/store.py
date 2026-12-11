"""薅羊毛情报库：种子快照、当日增量排序、有效期判定、负面评论过滤。

核心规则
1) seed：首次抓到的全量条目落库作为基线（is_seed=1）。
2) ingest：当日条目与种子比对，新增 / 有变动（价格、套餐、条件）排最前，
   未变动排后面，排序键 (rank, price)。
3) 有效期：按 valid_from / valid_to / purchase_window_days 判定，
   过期剔除、未生效进 pending，都不进当日可薅清单。
4) 负面评论：negative 有内容，或 review_score < 3.0 的条目进 blocked，
   不推荐、不进分享页；3.0-4.0 保留但标注提醒。
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
import uuid
from urllib.parse import quote
from datetime import date, datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
DEFAULT_DB = os.environ.get(
    "DEALS_DB",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "deals.db"),
)

# ---- 多城市 --------------------------------------------------------
# 一个城市一套库、一套种子；城市之间不共享基线，否则"新增"判定会被跨城污染。
CITY_SLUGS = {
    "银川": "yinchuan", "吴忠": "wuzhong", "中卫": "zhongwei",
    "固原": "guyuan", "石嘴山": "shizuishan",
    "沧州": "cangzhou", "献县": "xianxian", "任丘": "renqiu", "泊头": "botou",
    "天津": "tianjin", "津南区": "jinnan", "灵武": "lingwu",
}
DEFAULT_CITY = "银川"
BAIT_BASE = {"max_price": 3.0, "max_discount": 2.5}  # 引流价全局默认阈值
BAIT_OVERRIDES = {}                                 # 按 slug 覆盖，如 {"guyuan": {...}}

# ---- 品类分桶 ------------------------------------------------------
# 薅羊毛看的是"少掏钱"，所以桶内按到手价升序；跨品类不硬比（洗浴 11 元 vs 面粉 38 元没有可比性）。
BUCKET_ORDER = ["火锅自助", "快餐小吃", "正餐宴请", "超市米面油",
                "洗浴汗蒸", "洗车汽车", "丽人", "亲子景区", "其他"]
BUCKET_BY_CATEGORY = {
    "火锅": "火锅自助", "自助火锅": "火锅自助", "火锅鸡": "火锅自助", "烤鱼": "火锅自助",
    "快餐": "快餐小吃", "卤味": "快餐小吃", "米线": "快餐小吃", "早餐": "快餐小吃",
    "餐饮": "正餐宴请", "湘菜": "正餐宴请", "家常菜": "正餐宴请",
    "商超": "超市米面油", "生鲜": "超市米面油", "粮油": "超市米面油",
    "洗浴": "洗浴汗蒸", "汽车": "洗车汽车", "丽人": "丽人",
    "亲子": "亲子景区", "景区": "亲子景区",
}
# category 里"餐饮"是个大杂烩，用商品名再细分一层
_DINING_HOTPOT = re.compile(r"自助|火锅|涮|烤肉|串串|冒菜|铁锅|焖锅")
_DINING_FAST = re.compile(r"米线|面|粉|包子|早点|早餐|汉堡|麻辣烫|卤|水饺|馄饨|炒饭|盖饭|肉夹|粥")
FACE_RE = re.compile(r"([\d.]+)\s*元\s*(?:代金券|通用券|储值券|加油券|汽油券|券)")


def bucket_of(row: dict) -> str:
    """把 category 归到 9 个桶之一（吃喝再按商品名拆火锅／快餐／正餐）。"""
    cat = _s(row.get("category"))
    b = BUCKET_BY_CATEGORY.get(cat, "其他")
    if b == "正餐宴请":
        t = _s(row.get("product")) + _s(row.get("poi_name"))
        if _DINING_HOTPOT.search(t):
            b = "火锅自助"
        elif _DINING_FAST.search(t):
            b = "快餐小吃"
    return b


def is_voucher(row: dict) -> bool:
    """面额券／储值券：到手价接近面额（≥85%），本质是买卡，不是商品价。
    挂着具体商品的券（如"26元代金券｜鸡蛋一盘"到手 14.8）仍当商品算。"""
    p = _s(row.get("product"))
    if re.search(r"储值|充值", p):
        return True
    face = FACE_RE.search(p)
    if not face:
        return False
    price = row.get("price")
    if price is None:
        return True
    try:
        f = float(face.group(1))
    except ValueError:
        return False
    return f > 0 and float(price) / f >= 0.85


def _disc_rank(row: dict) -> float:
    """折扣力度：4 折 → 4.0，越小越狠；没写折的排后。"""
    m = re.match(r"([\d.]+)\s*折", _s(row.get("discount")))
    try:
        return float(m.group(1)) if m else 99.0
    except ValueError:
        return 99.0


def _price_key(row: dict) -> float:
    p = row.get("price")
    return float(p) if p is not None else 1e9


def sort_bucket(rows: list[dict]) -> list[dict]:
    """桶内排序：到手价升序 → 折扣更狠 → 评分更高。"""
    return sorted(rows, key=lambda r: (_price_key(r), _disc_rank(r), -(r.get("review_score") or 0)))


def group_buckets(rows: list[dict]) -> dict:
    """按桶分组，桶内已排好序。返回 {桶名: [条目...]}，按 BUCKET_ORDER 顺序。"""
    g: dict = {}
    for r in rows:
        g.setdefault(bucket_of(r), []).append(r)
    return {b: sort_bucket(g[b]) for b in BUCKET_ORDER if b in g}


def _city_clean(city) -> str:
    c = "" if city is None else str(city).strip()
    for suffix in ("市", "地区"):
        if len(c) > 1 and c.endswith(suffix):
            c = c[: -len(suffix)]
    return c or DEFAULT_CITY


# ---- 全国基础单位（regions.db） -----------------------------------
# 由 tools/build_regions.py 生成：31 省 / 334 地 / 2851 县（另 124 个功能区）。
# 这里只做"地名 → 库名"的解析，不碰抓取数据。
def _find_regions_db() -> str:
    """regions.db 可能跟脚本同目录，也可能在技能根/data（两套 store.py 结构不同）。"""
    env = os.environ.get("DEALS_REGIONS_DB")
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    for rel in ("data", os.path.join("..", "data"), os.path.join("..", "..", "data")):
        p = os.path.join(here, rel, "regions.db")
        if os.path.exists(p):
            return os.path.abspath(p)
    return os.path.join(here, "data", "regions.db")


REGIONS_DB = _find_regions_db()
PLACE_TAILS = ("自治区", "特别行政区", "自治州", "自治县", "市辖区", "省直辖", "地区", "省", "县", "区", "市", "盟", "旗")
_PLACE_TAILS = tuple(sorted(PLACE_TAILS, key=len, reverse=True))  # 长后缀先剥，"自治区"不能被"区"吃掉
_regions_cache = None
# 县级默认并入所属地级市库（一个区县的羊毛量撑不起一套基线，拆开就是一堆空库）。
# 只有父级是虚拟节点（省直辖县级市）或显式要独立建库时才用区县自己的 adcode。
CARVE_DISTRICT = False
DIRECT_CITIES = {"110000", "120000", "310000", "500000"}


def _regions() -> list[dict]:
    global _regions_cache
    if _regions_cache is None:
        rows = []
        if os.path.exists(REGIONS_DB):
            conn = sqlite3.connect(REGIONS_DB)
            conn.row_factory = sqlite3.Row
            rows = [dict(r) for r in conn.execute(
                "SELECT adcode,name,level,parent,kind,formal,slug,db_slug "
                "FROM regions ORDER BY level,adcode")]
            conn.close()
        _regions_cache = rows
    return _regions_cache


_SHORT_PROV = {
    "内蒙古自治区": "内蒙古", "广西壮族自治区": "广西", "宁夏回族自治区": "宁夏",
    "新疆维吾尔自治区": "新疆", "西藏自治区": "西藏",
    "香港特别行政区": "香港", "澳门特别行政区": "澳门",
}


def _bare(name) -> str:
    n = "" if name is None else str(name).strip()
    if n in _SHORT_PROV:
        return _SHORT_PROV[n]
    for t in _PLACE_TAILS:
        if len(n) > len(t) and n.endswith(t):
            return n[: -len(t)]
    return n


def region_lookup(name: str) -> list[dict]:
    """地名 → 候选基础单位。

    依次尝试：全名精确 → 去后缀同名 → "父名+子名"连写（宁夏银川 / 徐州鼓楼区）
    → 名字后缀 → 包含关系。歧义（如"鼓楼区"4 处）返回多条，由调用方收窄。
    """
    q = "" if name is None else str(name).strip()
    if not q or not _regions():
        return []
    rs = _regions()
    exact = [r for r in rs if r["name"] == q]
    if exact:
        return exact
    bare = _bare(q)
    if not bare:
        return []
    hit = [r for r in rs if _bare(r["name"]) == bare]
    if hit:
        return hit

    by_code = {r["adcode"]: r for r in rs}
    composed = []
    for r in rs:
        if r["level"] < 2:
            continue
        p = by_code.get(r["parent"] or "")
        if not p:
            continue
        for pn in (p["name"], _bare(p["name"])):
            for rn in (r["name"], _bare(r["name"])):
                if q == pn + rn:
                    composed.append(r)
    if composed:
        return composed

    suffix = [r for r in rs if r["level"] >= 2 and len(q) > len(r["name"])
              and q.endswith(r["name"])]
    pool = suffix or [r for r in rs if r["level"] >= 2 and bare in r["name"]]
    if len(pool) > 1:
        narrowed = []
        for r in pool:
            p = by_code.get(r["parent"] or "")
            if p and _bare(p["name"]) and _bare(p["name"]) in q:
                narrowed.append(r)
        if narrowed:
            return narrowed
    return pool[:8]


def region_of(city: str) -> dict | None:
    """唯一命中时返回该基础单位，歧义或无命中返回 None。"""
    hit = region_lookup(city)
    return hit[0] if len(hit) == 1 else None


def city_slug(city: str) -> str:
    name = _city_clean(city)
    if name in CITY_SLUGS:
        return CITY_SLUGS[name]
    hit = region_lookup(name)
    if len(hit) == 1:
        r = hit[0]
        if r["level"] == 3 and not CARVE_DISTRICT and r.get("formal"):
            p = next((x for x in _regions() if x["adcode"] == r["parent"]), None)
            if p and p.get("formal"):
                r = p                          # 实体地级市：并进去
            elif p and not p.get("formal"):
                g = next((x for x in _regions() if x["adcode"] == p["parent"]), None)
                if g and g["adcode"] in DIRECT_CITIES:
                    r = g                      # 直辖市的区/县：并到整个市，别拆成几十个碎库
        if r.get("db_slug"):
            return r["db_slug"]
        return r.get("slug") or r["adcode"]  # 6 位 adcode，全国唯一
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return ascii_slug or "unknown"


def set_city(conn: sqlite3.Connection, city: str) -> str:
    name = _city_clean(city)
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('city', ?)", (name,))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('city_slug', ?)", (city_slug(name),))
    conn.commit()
    return name


def get_city(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key='city'").fetchone()
    return (row["value"] if row else "") or DEFAULT_CITY


def city_bait(city: str) -> dict:
    merged = dict(BAIT_BASE)
    merged.update(BAIT_OVERRIDES.get(city_slug(city), {}))
    return merged

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    city TEXT,
    category TEXT,
    poi_name TEXT,
    address TEXT,
    product TEXT,
    price REAL,
    origin_price REAL,
    discount TEXT,
    saving REAL,
    conditions TEXT,
    valid_from TEXT,
    valid_to TEXT,
    purchase_window_days INTEGER,
    note TEXT,
    negative TEXT,
    review_score REAL,
    share_url TEXT,
    status TEXT,
    status_reason TEXT,
    content_hash TEXT,
    rank INTEGER,
    first_seen TEXT,
    last_seen TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS seeds (
    id TEXT PRIMARY KEY,
    seeded_at TEXT,
    label TEXT,
    item_count INTEGER
);
CREATE TABLE IF NOT EXISTS seed_items (
    seed_id TEXT,
    item_id TEXT,
    content_hash TEXT,
    price REAL,
    PRIMARY KEY (seed_id, item_id)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    ran_at TEXT,
    seed_id TEXT,
    new_count INTEGER,
    changed_count INTEGER,
    unchanged_count INTEGER,
    expired_count INTEGER,
    pending_count INTEGER,
    blocked_count INTEGER
);
CREATE TABLE IF NOT EXISTS price_history (
    item_id TEXT,
    seen_at TEXT,
    price REAL,
    content_hash TEXT,
    source TEXT DEFAULT 'ingest',
    PRIMARY KEY (item_id, seen_at)
);
CREATE TABLE IF NOT EXISTS presence (
    item_id TEXT,
    day TEXT,
    PRIMARY KEY (item_id, day)
);
CREATE TABLE IF NOT EXISTS change_log (
    item_id TEXT,
    seen_at TEXT,
    field TEXT,
    old_val TEXT,
    new_val TEXT
);
CREATE INDEX IF NOT EXISTS idx_change_log_item ON change_log(item_id, seen_at);
"""

RANK_LABELS = {0: "new", 1: "changed", 2: "unchanged"}


def now_iso() -> str:
    return datetime.now(TZ).replace(microsecond=0).isoformat()


def today() -> date:
    return datetime.now(TZ).date()


def connect(db_path: str = DEFAULT_DB) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def item_id_of(item: dict) -> str:
    if item.get("id"):
        return _s(item["id"])
    raw = "|".join([_s(item.get("poi_name")), _s(item.get("product"))])
    return "h:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def content_hash_of(item: dict) -> str:
    """内容指纹只认"人看得出差别"的字段。

    折扣、共省是派生字段，抓取时有时无（同一条今天给 8.1 折、明天不给），
    把它们放进指纹会让整城条目天天"有变动"，所以只留标题、到手价、条件、起止日、负面。
    """
    payload = {
        "product": _s(item.get("product")),
        "price": item.get("price"),
        "conditions": _s(item.get("conditions")),
        "valid_from": _s(item.get("valid_from")),
        "valid_to": _s(item.get("valid_to")),
        "negative": _s(item.get("negative")),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _parse_date(v):
    if not v:
        return None
    s = _s(v)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"(\d{1,2})\.(\d{1,2})", s)
    if m:
        return date(date.today().year, int(m.group(1)), int(m.group(2)))
    return None


def _migrate(conn: sqlite3.Connection) -> None:
    """老库补数据：price_history 补 source 列，presence 按 first_seen/last_seen 回填。

    只回填这两个已知日期，不做"每天都出现过"的猜测——宁可少报天数，不能虚报在榜时长。
    """
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(price_history)")]
    if cols and "source" not in cols:
        conn.execute("ALTER TABLE price_history ADD COLUMN source TEXT DEFAULT 'ingest'")
        conn.commit()
    try:
        n = conn.execute("SELECT COUNT(*) c FROM presence").fetchone()["c"]
    except sqlite3.Error:
        return
    if n:
        return
    rows = set()
    for r in conn.execute("SELECT id, first_seen, last_seen FROM items"):
        for raw in (r["first_seen"], r["last_seen"]):
            d = _parse_date(raw)
            if d:
                rows.add((r["id"], d.isoformat()))
    if rows:
        conn.executemany("INSERT OR IGNORE INTO presence (item_id, day) VALUES (?,?)", list(rows))
        conn.commit()


def evaluate_validity(item: dict, ref_day: date) -> tuple[str, str]:
    vf = _parse_date(item.get("valid_from"))
    vt = _parse_date(item.get("valid_to"))
    win = item.get("purchase_window_days")
    if vf and ref_day < vf:
        return "pending", f"valid_from {vf.isoformat()} 尚未生效"
    if vt and ref_day > vt:
        return "expired", f"valid_to {vt.isoformat()} 已过期"
    if win:
        base = _parse_date(item.get("last_seen")) or _parse_date(item.get("captured_at"))
        if base and ref_day > base + timedelta(days=int(win)):
            return "expired", f"购买后 {win} 天有效期已过（基准 {base.isoformat()}）"
    if not (vf or vt or win):
        return "active", "页面未标明截止日期，按在售状态保留，核销前需确认"
    return "active", "在有效期内"


def negative_reason(item: dict) -> str:
    """有明确负面反馈就返回原因，否则空串。"""
    neg = _s(item.get("negative"))
    if neg:
        return neg
    score = item.get("review_score")
    if score is not None:
        try:
            if float(score) < 3.0:
                return f"评分 {float(score):g} 分，低于 3.0"
        except (TypeError, ValueError):
            pass
    return ""


def _upsert(conn: sqlite3.Connection, item: dict, rank: int, ref_day: date) -> None:
    iid = item_id_of(item)
    ts = now_iso()
    # 覆盖前先把旧行留下来，才能记下"原文 → 改后文"的逐字段差异
    prev = conn.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    prev = dict(prev) if prev else {}
    # 抓取源这次没回负面/评分，不等于昨天的负面自动消失：留旧值，负面只加不减。
    # 否则每跑一次未带评价的批次，红字提醒就被写成“空”，等于把坑抹掉。
    if not _s(item.get("negative")) and _s(prev.get("negative")):
        item = dict(item, negative=prev.get("negative"))
    if item.get("review_score") is None and prev.get("review_score") is not None:
        item = dict(item, review_score=prev.get("review_score"))
    # 同理，这次没回的字段一律不拿空值覆盖旧值：原价、折扣、条件、起止日、购买窗口、套餐名、备注、地址。
    # 抓取接口时给时不给，覆盖一次就等于把上次好不容易抓到的信息抹掉（今天 15:00 那批就把原价、折扣、
    # “购买后 2 天内可用”全抹了）。只有明确抓到新值才改。
    keep = {}
    for f in ("origin_price", "discount", "saving", "conditions", "valid_from", "valid_to",
              "purchase_window_days", "product", "note", "address"):
        if not _s(item.get(f)) and _s(prev.get(f)):
            keep[f] = prev.get(f)
    if keep:
        item = dict(item, **keep)
    status, reason = evaluate_validity(item, ref_day)
    # 负面反馈只做提示、不剔除：状态照常 active，负面内容由 review_note 渲染成红字提示
    chash = content_hash_of(item)
    conn.execute(
        """INSERT INTO items (id, city, category, poi_name, address, product, price,
             origin_price, discount, saving, conditions, valid_from, valid_to,
             purchase_window_days, note, negative, review_score, share_url,
             status, status_reason, content_hash, rank, first_seen, last_seen)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
             price=excluded.price, origin_price=excluded.origin_price,
             discount=excluded.discount, saving=excluded.saving,
             product=excluded.product, conditions=excluded.conditions,
             valid_from=excluded.valid_from, valid_to=excluded.valid_to,
             purchase_window_days=excluded.purchase_window_days,
             note=excluded.note, negative=excluded.negative,
             review_score=excluded.review_score, share_url=excluded.share_url,
             status=excluded.status, status_reason=excluded.status_reason,
             content_hash=excluded.content_hash, rank=excluded.rank,
             last_seen=excluded.last_seen""",
        (
            iid, _s(item.get("city")) or get_city(conn), _s(item.get("category")),
            _s(item.get("poi_name")), _s(item.get("address")), _s(item.get("product")),
            item.get("price"), item.get("origin_price"), _s(item.get("discount")),
            item.get("saving"), _s(item.get("conditions")),
            _s(item.get("valid_from")), _s(item.get("valid_to")),
            item.get("purchase_window_days"), _s(item.get("note")),
            _s(item.get("negative")), item.get("review_score"), _s(item.get("share_url")),
            status, reason, chash, rank, ts, ts,
        ),
    )
    # 每次见到就记一行价，攒成价格流水，后面才能判"真便宜"还是"原价虚高"
    # 时间戳带微秒：同一秒内连跑两次（测试、补抓）也不会把上一行覆盖掉
    if item.get("price") is not None:
        conn.execute(
            "INSERT OR REPLACE INTO price_history (item_id, seen_at, price, content_hash, source)"
            " VALUES (?,?,?,?,?)",
            (iid, datetime.now(TZ).isoformat(timespec="microseconds"), item.get("price"), chash, "ingest"),
        )
    # 每见到一次就落一天的"在榜"痕迹（同一天重复跑只算一天），用来算在榜天数和"新上榜"
    conn.execute("INSERT OR IGNORE INTO presence (item_id, day) VALUES (?,?)",
                 (iid, ref_day.isoformat()))
    _log_changes(conn, iid, prev, item, ts)


TRACK_FIELDS = ("product", "price", "conditions", "valid_from", "valid_to", "negative", "review_score")
FIELD_LABELS = {
    "address": "地址", "product": "标题", "price": "到手价", "origin_price": "划线原价",
    "discount": "折扣", "conditions": "条件", "valid_from": "开始日", "valid_to": "截止日",
    "note": "备注", "negative": "差评提醒", "review_score": "评分",
}


def _norm_val(v) -> str:
    """把字段值归一化成可比较的字符串：None 当空、数字去尾零、文本去首尾空白。"""
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return str(v).strip()


# 标题里这些装饰符和表情常被商家来回改（今天“【单人自助】火锅”，明天“火锅”），
# 拿它判变动等于天天报“标题改了”，实际一个字的意思都没变。
_DECOR = re.compile(r"[【】\[\]（）()🔥🥇✨🎉‼️!！\s·・\-—_]+")


def _same_content(field: str, old: str, new: str) -> bool:
    """两个值是不是“实际没变”：只差装饰符、或同一件事换了说法。"""
    if old == new:
        return True
    if field in ("product", "conditions"):
        return _DECOR.sub("", old) == _DECOR.sub("", new)
    if field == "negative":
        # 负面只认“从无到有”或换了内容；同一件事换个说法（“差评：…”→“评论提及：…”）不算
        if not old:
            return False
        import difflib
        a, b = _DECOR.sub("", old), _DECOR.sub("", new)
        return difflib.SequenceMatcher(None, a, b).ratio() > 0.6
    return False


def _log_changes(conn: sqlite3.Connection, iid: str, prev: dict, item: dict, ts: str) -> None:
    """逐字段比对新旧内容，有差异就落一条变更流水（原文、改后文都留着）。"""
    if not prev:
        return
    for f in TRACK_FIELDS:
        old = _norm_val(prev.get(f))
        new = _norm_val(item.get(f))
        if _same_content(f, old, new):
            continue
        conn.execute(
            "INSERT INTO change_log (item_id, seen_at, field, old_val, new_val) VALUES (?,?,?,?,?)",
            (iid, ts, f, old, new),
        )


def seed(conn: sqlite3.Connection, items: list[dict], label: str = "") -> dict:
    seed_id = "seed-" + datetime.now(TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    seeded_at = now_iso()
    for it in items:
        _upsert(conn, it, rank=2, ref_day=today())
    set_city(conn, _s(items[0].get("city")) or get_city(conn))
    conn.execute(
        "INSERT INTO seeds (id, seeded_at, label, item_count) VALUES (?,?,?,?)",
        (seed_id, seeded_at, label or "baseline", len(items)),
    )
    for it in items:
        iid = item_id_of(it)
        row = conn.execute("SELECT content_hash, price FROM items WHERE id=?", (iid,)).fetchone()
        conn.execute(
            "INSERT OR REPLACE INTO seed_items (seed_id, item_id, content_hash, price) VALUES (?,?,?,?)",
            (seed_id, iid, row["content_hash"], row["price"]),
        )
    conn.commit()
    return {"seed_id": seed_id, "item_count": len(items), "seeded_at": seeded_at}


def _latest_seed(conn: sqlite3.Connection):
    return conn.execute("SELECT * FROM seeds ORDER BY seeded_at DESC LIMIT 1").fetchone()


def ingest(conn: sqlite3.Connection, items: list[dict], ref_day: date | None = None) -> dict:
    ref_day = ref_day or today()
    seed_row = _latest_seed(conn)
    cold_start = seed_row is None  # 新城市首跑：全部记为基线，不标"新增"
    seed_id = seed_row["id"] if seed_row else ""
    seed_map = {}
    if seed_id:
        for r in conn.execute("SELECT * FROM seed_items WHERE seed_id=?", (seed_id,)):
            seed_map[r["item_id"]] = dict(r)

    new, changed, unchanged, pending, removed, blocked = [], [], [], [], [], []
    baseline_n = 0
    for it in items:
        iid = item_id_of(it)
        old = seed_map.get(iid)
        chash = content_hash_of(it)
        if old is None:
            if cold_start:
                rank, label, delta = 2, "cold", "首次采集，记为基线"
                baseline_n += 1
            else:
                rank, label, delta = 0, "new", "种子中没有，本次新出现"
        elif old["content_hash"] != chash:
            rank, label = 1, "changed"
            oldp, newp = old["price"], it.get("price")
            if oldp is not None and newp is not None and abs(float(newp) - float(oldp)) >= 0.01:
                step = float(newp) - float(oldp)
                if step > 0:
                    label = "changed_up"
                    delta = f"价格 {oldp:g} → {newp:g}，涨 {step:.2f} 元"
                else:
                    label = "changed_down"
                    delta = f"价格 {oldp:g} → {newp:g}，降 {abs(step):.2f} 元"
            else:
                label = "changed_same"
                delta = "价格未变，套餐/条件/评价有更新"
        else:
            rank, label, delta = 2, "unchanged", "与种子一致"

        _upsert(conn, it, rank=rank, ref_day=ref_day)
        row = dict(conn.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone())
        row.update({"rank_label": label, "delta": delta})
        if row["status"] == "expired":
            removed.append(row)
        elif row["status"] == "pending":
            pending.append(row)
        elif row["status"] == "blocked":
            blocked.append(row)
        elif rank == 0:
            new.append(row)
        elif rank == 1:
            changed.append(row)
        else:
            unchanged.append(row)

    key = lambda r: (r["rank"], r["price"] if r["price"] is not None else 1e9)
    new.sort(key=key); changed.sort(key=key); unchanged.sort(key=key)
    attach_price_stats(conn, new + changed + unchanged)
    attach_expiry(new + changed + unchanged, ref_day)
    attach_presence(conn, new + changed + unchanged, ref_day)

    run_id = "run-" + datetime.now(TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    conn.execute(
        """INSERT INTO runs (run_id, ran_at, seed_id, new_count, changed_count, unchanged_count,
             expired_count, pending_count, blocked_count) VALUES (?,?,?,?,?,?,?,?,?)""",
        (run_id, now_iso(), seed_id, len(new), len(changed), len(unchanged), len(removed), len(pending), len(blocked)),
    )
    conn.commit()
    return {
        "run_id": run_id,
        "seed_id": seed_id,
        "stats": {
            "new": len(new), "changed": len(changed), "unchanged": len(unchanged),
            "expired_removed": len(removed), "pending_not_started": len(pending),
            "blocked_negative": len(blocked), "baseline": baseline_n,
        },
        "items": new + changed + unchanged,
        "pending": pending,
        "removed": removed,
        "blocked": blocked,
    }


def validate_all(conn: sqlite3.Connection, ref_day: date | None = None) -> dict:
    ref_day = ref_day or today()
    out = {"expired": [], "pending": [], "blocked": [], "active": 0}
    for r in conn.execute("SELECT * FROM items"):
        item = dict(r)
        status, reason = evaluate_validity(item, ref_day)
        conn.execute("UPDATE items SET status=?, status_reason=?, last_seen=? WHERE id=?",
                     (status, reason, now_iso(), item["id"]))
        if status == "expired":
            out["expired"].append({"id": item["id"], "poi_name": item["poi_name"], "reason": reason})
        elif status == "pending":
            out["pending"].append({"id": item["id"], "poi_name": item["poi_name"], "reason": reason})
        elif status == "blocked":
            out["blocked"].append({"id": item["id"], "poi_name": item["poi_name"], "reason": reason})
        else:
            out["active"] += 1
    conn.commit()
    return out


HISTORY_DAYS = 30


def price_stats(conn: sqlite3.Connection, days: int = HISTORY_DAYS) -> dict:
    """按 price_history 算每个条目的：近 N 天最低、记录条数、相对 7 天前的涨跌。

    记录不足 3 条不判"历史最低"——只抓过一两次就喊最低，等于骗人。
    """
    now = datetime.now(TZ).replace(microsecond=0)
    cut_n = (now - timedelta(days=days)).isoformat()
    cut_7 = (now - timedelta(days=7)).isoformat()
    recs: dict[str, list[tuple[str, float]]] = {}
    for r in conn.execute(
            "SELECT item_id, seen_at, price FROM price_history"
            " WHERE price IS NOT NULL AND COALESCE(source,'ingest')='ingest'"
            " ORDER BY item_id, seen_at"):
        recs.setdefault(r["item_id"], []).append((r["seen_at"], r["price"]))
    out = {}
    for iid, rows in recs.items():
        win = [p for t, p in rows if t >= cut_n] or [p for _, p in rows]
        low = min(win)
        cur = rows[-1][1]
        prev = None
        for t, p in rows:
            if t <= cut_7:
                prev = p
        delta = None if prev is None else round(cur - prev, 2)
        out[iid] = {
            "n": len(rows),
            "low": low,
            "cur": cur,
            "delta": delta,
            "is_low": len(rows) >= 3 and cur <= low + 1e-9,
            "is_up": delta is not None and delta > 0.01,
            "is_down": delta is not None and delta < -0.01,
        }
    return out


def attach_price_stats(conn: sqlite3.Connection, rows: list[dict], days: int = HISTORY_DAYS) -> list[dict]:
    """把价格流水结论挂到条目上，页面和日报都用这几个字段。"""
    stats = price_stats(conn, days)
    for r in rows:
        s = stats.get(r.get("id")) or {}
        r["hist_n"] = s.get("n", 0)
        r["hist_low"] = s.get("low")
        r["hist_delta"] = s.get("delta")
        r["hist_is_low"] = bool(s.get("is_low"))
        r["hist_is_up"] = bool(s.get("is_up"))
    return rows


def price_note(r: dict, days: int = HISTORY_DAYS) -> str:
    """一句话的价格结论，没结论就回空串。"""
    if not r.get("hist_n"):
        return ""
    if r.get("hist_is_up") and r.get("hist_delta") is not None:
        return f"较上周涨 {r['hist_delta']:g} 元"
    if r.get("hist_is_low"):
        return f"近 {days} 天最低"
    if r.get("hist_delta") is not None and r["hist_delta"] < -0.01:
        return f"较上周降 {abs(r['hist_delta']):g} 元"
    return ""


def attach_prev_price(conn: sqlite3.Connection, rows: list[dict],
                      ref_day: date | None = None) -> list[dict]:
    """挂"上一轮"价格：取比今天更早的最近一条价格记录；查不到就退回基线价。

    目的是给日报一个能看懂的涨跌标记——今天价 vs 上次价，不再只写"有变动"。
    """
    ref = (ref_day or today()).isoformat()
    for r in rows:
        # 补录价（source='backfill'）是从旧日报倒推的，不是当天真抓到的，不能拿来当涨跌基准
        prev = conn.execute(
            "SELECT price FROM price_history WHERE item_id=? AND substr(seen_at,1,10) < ? "
            "AND COALESCE(source,'ingest') <> 'backfill' "
            "ORDER BY seen_at DESC LIMIT 1", (r["id"], ref)).fetchone()
        pp = prev["price"] if prev else None
        if pp is None:
            seedp = conn.execute(
                "SELECT price FROM seed_items WHERE item_id=? ORDER BY rowid DESC LIMIT 1",
                (r["id"],)).fetchone()
            pp = seedp["price"] if seedp else None
        r["prev_price"] = pp
        cur = r.get("price")
        if pp is None or cur is None:
            r["change_dir"], r["change_delta"] = "", None
        elif abs(float(cur) - float(pp)) < 0.01:
            r["change_dir"], r["change_delta"] = "same", 0.0
        else:
            r["change_delta"] = round(float(cur) - float(pp), 2)
            r["change_dir"] = "up" if r["change_delta"] > 0 else "down"
    return rows


def change_tag(r: dict) -> str:
    """涨跌/持平的短标记，供日报与页面共用。"""
    d = r.get("change_dir") or ""
    pp, cur = r.get("prev_price"), r.get("price")
    if d == "up" and pp is not None and cur is not None:
        return f"↑ 涨 {r['change_delta']:g} 元（{pp:g} → {cur:g}）"
    if d == "down" and pp is not None and cur is not None:
        return f"↓ 降 {abs(r['change_delta']):g} 元（{pp:g} → {cur:g}）"
    if d == "same" and r.get("rank") == 1:
        return "＝ 价格没动（套餐/条件有更新）"
    return ""


def attach_changes(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    """挂最近一次变更流水里的字段级差异（原文 / 改后文都留着）。"""
    for r in rows:
        last = conn.execute(
            "SELECT seen_at FROM change_log WHERE item_id=? ORDER BY seen_at DESC LIMIT 1",
            (r["id"],)).fetchone()
        if not last:
            r["changes"] = []
            continue
        r["changes"] = [dict(x) for x in conn.execute(
            "SELECT field, old_val, new_val FROM change_log WHERE item_id=? AND seen_at=? ORDER BY rowid",
            (r["id"], last["seen_at"]))]
        # 原文价在今天之前从未以真实抓取出现过（只当天抓到、或只是补录口径），
        # 就不算可靠基准：涨跌标记与“原文 → 改后”都不成立，流水留档但不上页面。
        r["price_old_stale"] = False
        for c in r["changes"]:
            if c["field"] != "price" or not c["old_val"]:
                continue
            try:
                v = float(c["old_val"])
            except (TypeError, ValueError):
                continue
            prior = conn.execute(
                "SELECT 1 FROM price_history WHERE item_id=? AND abs(price-?)<0.005 "
                "AND substr(seen_at,1,10)<substr(?,1,10) "
                "AND COALESCE(source,'ingest')<>'backfill' LIMIT 1",
                (r["id"], v, last["seen_at"])).fetchone()
            if not prior:
                r["price_old_stale"] = True
    return rows


def changed_text(r: dict, max_len: int = 60) -> str:
    """把变更流水写成“标题「旧」→「新」；条件「旧」→「新」”。

    价格不在这里重复：上面 `change_tag` 已经写了“涨/降 X 元（旧 → 新）”，再写一遍只是噪音。
    只有拿不到上一轮价格、`change_tag` 为空时才补一句“到手价 旧 → 新”。
    """
    out = []
    for c in r.get("changes") or []:
        if c["field"] not in TRACK_FIELDS:
            continue
        lab = FIELD_LABELS.get(c["field"], c["field"])
        o, n = c["old_val"], c["new_val"]
        if c["field"] == "price":
            if r.get("change_dir") or r.get("price_old_stale"):
                continue
            try:
                d = float(n) - float(o)
                out.append(f"{lab} {o} → {n}（{'涨' if d > 0 else '降'} {abs(d):g} 元）")
                continue
            except (TypeError, ValueError):
                pass
        if len(o) > max_len:
            o = o[:max_len] + "…"
        if len(n) > max_len:
            n = n[:max_len] + "…"
        if not o:
            out.append(f"{lab}新增：{n}")
            continue
        if not n:
            continue
        out.append(f"{lab}「{o}」→「{n}」")
    return "；".join(out)


# 只挑“评论里提到的具体内容”，不写判断：差评是主观的，3 块 8 的羊杂嫌肉少不算坑
REVIEW_KEYS = ("差评", "评论", "提及", "另收", "额外收", "只能", "只开到", "排队",
               "偏酸", "缩水", "不符", "虚假", "拒", "自带", "限时", "称重", "加价")
_LEAD = re.compile(
    r"^(个别|部分|多条|有|历史)?(评论区|评论|差评)(多次)?"
    r"(提到|称|反映|指出|说|提及)?(过)?(里|区)?(有)?(个)?"
    r"(买家|顾客|用户|网友|人)?[：:，, ]*")


def review_note(r: dict) -> str:
    """从备注里抽出评论相关的句子，做成中性提示：只说评论讲了什么，不做褒贬结论。"""
    src = "；".join(x for x in (_s(r.get("note")), _s(r.get("negative"))) if x)
    if not src:
        return ""
    picked = []
    for seg in re.split(r"[；;。：]", src):
        seg = seg.strip()
        if not seg or not any(k in seg for k in REVIEW_KEYS):
            continue
        while True:
            m = _LEAD.match(seg)
            if not m or m.end() == 0:
                break
            seg = seg[m.end():].strip()
        if len(seg) < 4:
            continue
        # 同一句常同时挂在 note 和 negative 上，短句被长句包含时只留长的
        if any(seg in p for p in picked):
            continue
        picked = [p for p in picked if not (p in seg)]
        picked.append(seg)
    if not picked:
        return ""
    score = r.get("review_score")
    head = f"评分 {score:g}；" if isinstance(score, (int, float)) else ""
    return f"{head}评论提及：{'；'.join(picked)}"


EXPIRY_SOON_DAYS = 3


def days_left(row: dict, ref_day: date | None = None) -> int | None:
    """离截止还有几天；没有截止信息返回 None（不猜）。"""
    ref = ref_day or today()
    vt = _parse_date(row.get("valid_to"))
    if vt:
        d = (vt - ref).days
        return d if d >= 0 else None
    win = row.get("purchase_window_days")
    if win:
        base = _parse_date(row.get("last_seen")) or _parse_date(row.get("captured_at"))
        if base:
            d = (base + timedelta(days=int(win)) - ref).days
            return d if d >= 0 else None
    return None


def attach_expiry(rows: list[dict], ref_day: date | None = None) -> list[dict]:
    ref = ref_day or today()
    for r in rows:
        r["days_left"] = days_left(r, ref)
    return rows


def expiry_note(r: dict) -> str:
    d = r.get("days_left")
    if d is None:
        return ""
    if d == 0:
        return "今天到期"
    if d <= EXPIRY_SOON_DAYS:
        return f"剩 {d} 天"
    return ""


def presence_map(conn: sqlite3.Connection) -> dict:
    out = {}
    for r in conn.execute(
            "SELECT item_id, COUNT(*) n, MIN(day) first_day FROM presence GROUP BY item_id"):
        out[r["item_id"]] = {"n": r["n"], "first": r["first_day"]}
    return out


def attach_presence(conn: sqlite3.Connection, rows: list[dict],
                    ref_day: date | None = None) -> list[dict]:
    """把"在榜几天、是不是今天第一次上榜"挂到条目上。"""
    ref = (ref_day or today()).isoformat()
    m = presence_map(conn)
    for r in rows:
        p = m.get(r.get("id")) or {}
        r["days_on"] = p.get("n", 0)
        r["first_day"] = p.get("first")
        r["is_new_today"] = p.get("first") == ref
    return rows


def presence_note(r: dict) -> str:
    if r.get("is_new_today"):
        return "新上榜"
    n = r.get("days_on") or 0
    if n >= 2:
        return f"在榜 {n} 天"
    return ""


def add_items(conn: sqlite3.Connection, items: list[dict], rank: int = 0,
              ref_day: date | None = None) -> list[dict]:
    """手动加单：直接 upsert（走同一套有效期/负面判定），不建种子、不记 run。"""
    ref = ref_day or today()
    out = []
    for it in items:
        _upsert(conn, it, rank=rank, ref_day=ref)
        out.append(dict(conn.execute("SELECT * FROM items WHERE id=?",
                                     (item_id_of(it),)).fetchone()))
    conn.commit()
    attach_price_stats(conn, out)
    attach_expiry(out, ref)
    attach_presence(conn, out, ref)
    return out


def list_active(conn: sqlite3.Connection, limit: int = 50, include_pending: bool = False) -> dict:
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM items WHERE status='active' ORDER BY rank ASC, price ASC LIMIT ?", (limit,))]
    for r in rows:
        r.setdefault("rank_label", RANK_LABELS.get(r.get("rank"), ""))
    attach_price_stats(conn, rows)
    attach_expiry(rows)
    attach_presence(conn, rows)
    attach_prev_price(conn, rows)
    attach_changes(conn, rows)
    for r in rows:
        if r.get("rank") != 1:
            continue
        d = r.get("change_dir")
        r["rank_label"] = {"up": "changed_up", "down": "changed_down",
                           "same": "changed_same"}.get(d, r.get("rank_label", "changed"))
        extra = changed_text(r)
        r.setdefault("delta", (change_tag(r) or "价格未变，套餐/条件/评价有更新")
                     + (f"；{extra}" if extra else ""))
    out = {"count": len(rows), "items": rows}
    if include_pending:
        out["pending"] = [dict(r) for r in conn.execute(
            "SELECT * FROM items WHERE status='pending' ORDER BY valid_from ASC")]
        out["blocked"] = [dict(r) for r in conn.execute(
            "SELECT * FROM items WHERE status='blocked' ORDER BY price ASC")]
    return out


def is_bait(row: dict, city: str = "") -> bool:
    """到手价 <= max_price 或折扣 <= max_discount 折，按开业引流价处理（阈值可按城市覆盖）。"""
    th = city_bait(city or _city_clean(row.get("city")))
    price = row.get("price")
    if price is not None and price <= th["max_price"]:
        return True
    m = re.match(r"([\d.]+)\s*折", _s(row.get("discount")))
    if m:
        try:
            return float(m.group(1)) <= th["max_discount"]
        except ValueError:
            return False
    return False


def report_markdown(conn: sqlite3.Connection) -> str:
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM items WHERE status='active' ORDER BY rank ASC, price ASC")]
    attach_price_stats(conn, rows)
    attach_expiry(rows)
    attach_presence(conn, rows)
    attach_prev_price(conn, rows)
    attach_changes(conn, rows)
    urgent = [r for r in rows if r.get("days_left") is not None and 0 <= r["days_left"] <= EXPIRY_SOON_DAYS]
    urgent.sort(key=lambda r: (r["days_left"], r["price"] if r["price"] is not None else 1e9))
    urgent_ids = {r["id"] for r in urgent}
    rows = [r for r in rows if r["id"] not in urgent_ids]
    # 未生效的一律不出现在日报里，到日由 validate_all 转 active 自然登榜
    lines = [f"# {get_city(conn)}薅羊毛日报（{today().isoformat()}）", "",
             f"有效 {len(rows) + len(urgent)} 条" + (f"｜快到期 {len(urgent)} 条" if urgent else ""), ""]
    md = oil_block_md(get_city(conn))
    if md:
        lines += [md, ""]
    if urgent:
        lines += [f"## 快到期（{EXPIRY_SOON_DAYS} 天内，{len(urgent)} 条）", ""]
        for r in urgent:
            price = f"{r['price']:g} 元" if r["price"] is not None else "—"
            lines.append(f"- **{r['poi_name']}**｜{r['product']}｜{price}｜{expiry_note(r)}"
                         f"（截止 {r['valid_to'] or '未标注'}）")
        lines.append("")
    # 与页面同口径：分品类桶、桶内按到手价升序；面额券单列，不参与到手价排行
    vouchers = [r for r in rows if is_voucher(r)]
    buckets = group_buckets([r for r in rows if not is_voucher(r)])
    total_goods = sum(len(v) for v in buckets.values())
    if buckets:
        lines += [f"共 {total_goods} 条，按品类分桶、桶内到手价从低到高。标【引流价】的是 1 元档／2.5 折内，标【新】的是今天头一次出现。", ""]
    for name, items in buckets.items():
        lines += [f"## {name}（{len(items)}）", ""]
        for r in items:
            price = f"{r['price']:g} 元" if r["price"] is not None else "—"
            pnote = price_note(r)
            price += f"（{pnote}）" if pnote else ""
            extra = f"，{r['discount']}" if r["discount"] else ""
            bait = "【引流价】" if is_bait(r, get_city(conn)) else ""
            if _s(r.get("first_seen"))[:10] == today().isoformat():
                bait += "【新】"
            pn = f"（{presence_note(r)}）" if presence_note(r) else ""
            lines.append(f"- {bait}**{r['poi_name']}**{pn}｜{r['product']}｜{price}{extra}｜{r['address']}")
            ct = change_tag(r)
            if ct:
                lines.append(f"  - 变动：{ct}")
                cx = changed_text(r)
                if cx:
                    lines.append(f"  - 原文：{cx}")
            en = expiry_note(r)
            if en:
                lines.append(f"  - 截止：{r['valid_to'] or ''}（{en}）")
            if r["status_reason"]:
                lines.append(f"  - 有效期：{r['status_reason']}")
            rv = review_note(r)
            if rv:
                lines.append(f"  - 评论：{rv}")
            share = r["share_url"] or ("https://www.douyin.com/search/" + quote(r["poi_name"]))
            lines.append(f"  - 链接：{share}")
        lines.append("")
    if vouchers:
        lines += [f"## 面额券（{len(vouchers)}）", "",
                  "到手价接近面额（9 折上下），本质是买卡／充值，不是商品价，不参与上面的到手价排行。", ""]
        for r in sorted(vouchers, key=lambda r: (_disc_rank(r), _price_key(r))):
            price = f"{r['price']:g} 元" if r["price"] is not None else "—"
            extra = f"，{r['discount']}" if r["discount"] else ""
            lines.append(f"- **{r['poi_name']}**｜{r['product']}｜{price}{extra}｜{r['address']}")
        lines.append("")
    return "\n".join(lines)

SHARE_CSS = """
@font-face{font-family:"Noto Sans SC";font-style:normal;font-weight:400;font-display:swap;
src:url("https://cdn.jsdelivr.net/npm/@fontsource/noto-sans-sc@5.0.0/files/noto-sans-sc-chinese-simplified-400-normal.woff2") format("woff2")}
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e8ecf3;--dim:#8b94a7;--accent:#58c26a;--hot:#ffb64d;--bar:rgba(15,17,21,.93);--hotline:rgba(255,182,77,.45);--hotbg1:rgba(255,182,77,.08);--hotbg2:rgba(23,26,33,.9);--rv:#ff8a7a;--rv:#ff8a7a;--warn:#e0a83c;--hint:#e0a83c}
@media (prefers-color-scheme: light){:root:not([data-theme]){--bg:#f5f6f8;--card:#ffffff;--line:#e3e7ee;--fg:#1b1f27;--dim:#6b7484;--accent:#127a3d;--hot:#a35f00;--bar:rgba(245,246,248,.94);--hotline:rgba(163,95,0,.38);--hotbg1:rgba(255,196,80,.18);--hotbg2:rgba(255,255,255,.96);--rv:#b03a2e;--rv:#b03a2e;--warn:#8f5c00;--hint:#8f5c00}}
html[data-theme="light"]{--bg:#f5f6f8;--card:#ffffff;--line:#e3e7ee;--fg:#1b1f27;--dim:#6b7484;--accent:#127a3d;--hot:#a35f00;--bar:rgba(245,246,248,.94);--hotline:rgba(163,95,0,.38);--hotbg1:rgba(255,196,80,.18);--hotbg2:rgba(255,255,255,.96);--rv:#b03a2e;--warn:#8f5c00;--hint:#8f5c00}
html[data-theme="dark"]{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e8ecf3;--dim:#8b94a7;--accent:#58c26a;--hot:#ffb64d;--bar:rgba(15,17,21,.93);--hotline:rgba(255,182,77,.45);--hotbg1:rgba(255,182,77,.08);--hotbg2:rgba(23,26,33,.9);--rv:#ff8a7a;--warn:#e0a83c;--hint:#e0a83c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.6 "Noto Sans SC","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:28px 18px 60px}
h1{font-size:22px;margin:0 0 6px}p.sub{color:var(--dim);margin:0 0 22px;font-size:13px}
h2{font-size:15px;margin:26px 0 10px;color:var(--accent);letter-spacing:.5px}
.deal{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 15px;margin:0 0 10px}
.row{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
.name{font-weight:600;font-size:15px}.price{font-weight:700;color:var(--accent);white-space:nowrap}
.meta{color:var(--dim);font-size:12.5px;margin-top:4px}
.tag{display:inline-block;font-size:11px;padding:1px 7px;border-radius:999px;border:1px solid var(--line);color:var(--dim);margin-left:6px}
.warn{color:var(--warn);font-size:12px;margin-top:6px}
.rv{color:var(--rv);font-size:12px;margin-top:6px}
.foot{color:var(--dim);font-size:12px;margin-top:30px;border-top:1px solid var(--line);padding-top:14px}
.topbar{position:sticky;top:0;z-index:9;display:flex;justify-content:flex-end;gap:8px;margin:-28px -18px 16px;padding:10px 18px;background:var(--bar);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.topbar button{appearance:none;cursor:pointer;font:13px/1 inherit;padding:7px 15px;border-radius:999px;border:1px solid var(--accent);background:transparent;color:var(--accent)}
.topbar button:active{background:rgba(88,194,106,.16)}
.topbar button.ok{border-color:var(--dim);color:var(--dim)}
h2.hot{color:var(--hot)}
h2.plain{color:var(--dim);font-weight:400;font-size:13px;letter-spacing:0}
.cnt{color:var(--dim);font-size:11.5px;font-weight:400;letter-spacing:0;white-space:nowrap}
details.fold{margin:26px 0 10px}
details.fold>summary{cursor:pointer;list-style:none;display:flex;align-items:baseline;justify-content:space-between;gap:10px;padding:9px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card)}
details.fold>summary::-webkit-details-marker{display:none}
details.fold>summary>h2{margin:0}
details.fold[open]>summary{border-radius:10px 10px 0 0;border-bottom-color:transparent}
.t-unfold{display:none}
details[open] .t-fold{display:none}
details[open] .t-unfold{display:inline}
details.fold.oilfold{margin:0 0 12px}
details.fold.oilfold>summary{border:1px solid var(--hotline);border-radius:12px;background:var(--card);padding:12px 15px}
details.fold.oilfold[open]>summary{border-radius:12px 12px 0 0;border-bottom-color:transparent}
.oilfold .oilk{font-weight:600;font-size:15px;color:var(--hot)}
.oilfold .oilp{font-weight:700;font-size:19px;color:var(--hot);white-space:nowrap}
.hint{color:var(--hint);font-size:12.5px;margin:-4px 0 12px}
.deal.hot{border-color:var(--hotline);background:linear-gradient(180deg,var(--hotbg1),var(--hotbg2))}
.deal.hot .price{color:var(--hot)}
.tag.low{color:var(--accent);border-color:var(--accent)}
.tag.up{color:var(--warn);border-color:var(--warn)}
.tag.new{color:var(--accent);border-color:var(--accent)}
.oil{background:var(--card);border:1px solid var(--hotline);border-radius:12px;padding:13px 15px;margin:0 0 12px}
.oilfold .oil{border-radius:0 0 12px 12px;border-top:none;margin:0}
.oil .row{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
.oil .name{font-weight:600;font-size:15px;color:var(--hot)}
.oil .price{font-weight:700;font-size:19px;color:var(--hot);white-space:nowrap}
.oil .meta{color:var(--dim);font-size:12.5px;margin-top:5px}
.oil .save{color:var(--accent);font-weight:600}
.oil .tip{color:var(--dim);font-size:11.5px;margin-top:6px}
"""

SHOT_JS = """<script src="https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js"></script>
<script>
var SHOT_IMG=null,SHOT_URL=null,SHOT_COPIED=null,SHOT_WHY='';
document.addEventListener('DOMContentLoaded',function(){try{preBlob();}catch(e){}var sb=document.getElementById('sharebtn');if(sb&&!navigator.share){sb.style.display='none';}});
function done2(t){var b=document.getElementById('shotbtn');if(!b)return;b.textContent=t;b.className='';setTimeout(function(){b.textContent='存长图';},1800);}
function shotFallback(){var s=document.createElement('script');s.src='https://unpkg.com/html2canvas@1.4.1/dist/html2canvas.min.js';s.onload=function(){saveImage();};s.onerror=function(){done2('加载失败');};document.head.appendChild(s);}
var SHOT_BLOB=null,SHOT_PRE=null;
function pngUrl(){return window.SHOT_PNG||'';}
function preBlob(){
  if(!pngUrl())return Promise.resolve(null);
  if(SHOT_BLOB)return Promise.resolve(SHOT_BLOB);
  if(!SHOT_PRE){
    SHOT_PRE=fetch(pngUrl()).then(function(r){return r.blob();}).then(function(b){SHOT_BLOB=b;return b;}).catch(function(){return null;});
  }
  return SHOT_PRE;
}
function shareImage(){
  var b=document.getElementById('sharebtn');
  function done(t){if(!b)return;b.textContent=t;b.className='';setTimeout(function(){b.textContent='发微信';},1800);}
  if(!pngUrl()){done('未配长图');return;}
  preBlob().then(function(bl){
    if(!bl){done('读取失败');return;}
    if(window.File&&navigator.share){
      try{
        var f=new File([bl],(document.title||'dailly')+'.png',{type:'image/png'});
        var can=(!navigator.canShare)||navigator.canShare({files:[f]});
        if(can){
          navigator.share({files:[f],title:document.title||'今日羊毛'}).then(function(){done('已发出');},function(e){done(e&&e.name==='AbortError'?'已取消':'分享失败');});
          return;
        }
      }catch(e){}
    }
    try{
      if(window.ClipboardItem&&navigator.clipboard&&navigator.clipboard.write){
        navigator.clipboard.write([new ClipboardItem({'image/png':bl})]).then(function(){done('已复制');},function(e){done((e&&e.name==='NotAllowedError')?'网页无剪贴板权限':'此机不支持');});
      }else done('此机不支持');
    }catch(e){done('此机不支持');}
  });
}
function bgcOf(){var c=(getComputedStyle(document.body)||{}).backgroundColor||'';return (!c||c==='rgba(0, 0, 0, 0)'||c==='transparent')?'#12141a':c;}
function shotTip(){
  var t=document.getElementById('shottip');if(!t)return;
  if(SHOT_COPIED===true){t.innerHTML='<b>长图已复制到剪贴板</b><br>切到微信 / QQ 等软件，在输入框长按点「粘贴」再发送';t.style.color='#7ee787';}
  else if(SHOT_COPIED===false){t.innerHTML=(window.SHOT_WHY||'这台手机不支持复制图片')+'<br>图已经显示在下面，要发出去请用聊天里那张';t.style.color='#f3b7b7';}
  else if(SHOT_COPIED==='?'){t.innerHTML='没收到系统的复制确认<br>点下面「复制长图」重试，或直接用聊天里发的那张';t.style.color='#f3c9a0';}
  else{t.textContent='正在复制到剪贴板…';t.style.color='#f2f2f2';}
}
function shotCopy(){
  if(!SHOT_IMG&&pngUrl()){
    try{
      if(window.ClipboardItem&&navigator.clipboard&&navigator.clipboard.write){
        navigator.clipboard.write([new ClipboardItem({'image/png':preBlob()})]).then(function(){SHOT_COPIED=true;shotTip();},function(){SHOT_COPIED=false;shotTip();});
      }else{SHOT_COPIED=false;shotTip();}
    }catch(e){SHOT_COPIED=false;shotTip();}
    return;
  }
  if(!SHOT_IMG){return;}
  try{
    if(window.ClipboardItem&&navigator.clipboard&&navigator.clipboard.write){
      navigator.clipboard.write([new ClipboardItem({'image/png':SHOT_IMG})]).then(function(){SHOT_COPIED=true;shotTip();},function(e){SHOT_COPIED=false;SHOT_WHY=(e&&e.name==='NotAllowedError')?'这台机禁止网页用剪贴板，请用聊天里的长图':'复制被系统拒绝';shotTip();});
    }else{SHOT_COPIED=false;shotTip();}
  }catch(e){SHOT_COPIED=false;shotTip();}
}
function saveImage(){
  var b=document.getElementById('shotbtn'),bar=document.querySelector('.topbar');
  if(pngUrl()){
    SHOT_COPIED=null;
    shotOverlay(pngUrl());
    return;
  }
  if(!window.html2canvas){b.textContent='出图中…';shotFallback();return;}
  var old=bar?bar.style.display:'';
  b.textContent='出图中…';b.className='ok';
  if(bar)bar.style.display='none';
  SHOT_COPIED=null;
  var p=html2canvas(document.querySelector('.wrap'),{scale:1.5,backgroundColor:bgcOf(),useCORS:true,logging:false,windowWidth:760,width:760,scrollX:0,scrollY:-window.scrollY}).then(function(c){
    if(bar)bar.style.display=old;
    return new Promise(function(res,rej){c.toBlob(function(bl){bl?res(bl):rej(new Error('blob'));},'image/png');});
  });
  var ok=false;
  try{
    if(window.ClipboardItem&&navigator.clipboard&&navigator.clipboard.write){
      navigator.clipboard.write([new ClipboardItem({'image/png':p})]).then(function(){SHOT_COPIED=true;shotTip();},function(){SHOT_COPIED=false;shotTip();});
      ok=true;
    }
  }catch(e){ok=false;}
  if(!ok){SHOT_COPIED=false;}
  setTimeout(function(){if(SHOT_COPIED===null){SHOT_COPIED='?';shotTip();}},6000);
  p.then(function(bl){
    SHOT_IMG=bl;if(SHOT_URL){URL.revokeObjectURL(SHOT_URL);}
    SHOT_URL=URL.createObjectURL(bl);shotOverlay(SHOT_URL);shotTip();
  }).catch(function(e){if(bar)bar.style.display=old;done2('出图失败');});
}
function shotOverlay(url){
  var o=document.createElement('div');
  o.id='shotmask';
  o.style.cssText='position:fixed;top:0;left:0;right:0;bottom:0;z-index:9999;background:rgba(0,0,0,.9);overflow:auto;padding:44px 10px 40px;text-align:center;-webkit-overflow-scrolling:touch';
  var x=document.createElement('button');
  x.textContent='×';
  x.style.cssText='position:fixed;top:8px;right:10px;width:40px;height:40px;border-radius:20px;border:0;background:#fff;color:#111;font-size:22px;line-height:1;z-index:10000';
  x.onclick=function(){if(o.parentNode)o.parentNode.removeChild(o);};
  var tip=document.createElement('div');
  tip.id='shottip';
  tip.style.cssText='color:#f2f2f2;font:13px/1.9 -apple-system,BlinkMacSystemFont,sans-serif;margin:0 6px 12px';
  tip.textContent='只能预览；这台手机的网页存不了图，要发出去请用聊天里那张';
  var bar=null;
  var img=document.createElement('img');
  img.id='shotimg';img.src=url;
  img.style.cssText='width:100%;max-width:760px;display:block;margin:0 auto;border-radius:8px;background:#fff';
  o.appendChild(x);o.appendChild(tip);o.appendChild(img);
  document.body.appendChild(o);o.scrollTop=0;
  var sb=document.getElementById('shotbtn');if(sb){sb.textContent='存长图';sb.className='';}
}
</script>"""

THEME_JS = """<script>
(function(){try{var t=localStorage.getItem('deals-theme');if(t==='light'||t==='dark')document.documentElement.dataset.theme=t;}catch(e){}
function cur(){var t2=document.documentElement.dataset.theme;
 if(!t2){t2=(window.matchMedia&&matchMedia('(prefers-color-scheme: light)').matches)?'light':'dark';}return t2;}
function label(){var b=document.getElementById('thbtn');if(b)b.textContent=cur()==='light'?'深色':'浅色';}
window.dealsToggleTheme=function(){var next=cur()==='light'?'dark':'light';
 document.documentElement.dataset.theme=next;try{localStorage.setItem('deals-theme',next);}catch(e){}label();};
document.addEventListener('DOMContentLoaded',label);
try{matchMedia('(prefers-color-scheme: light)').addEventListener('change',label);}catch(e){}
window.dealsFoldAll=function(open){var ns=document.querySelectorAll('details.fold');
 for(var i=0;i<ns.length;i++){ns[i].open=!!open;}};
})();
</script>"""

COPY_JS = """<script>
function copyAll(){
  var t=document.getElementById('copytext').textContent, b=document.getElementById('cpbtn');
  function ok(){b.textContent='已复制';b.className='ok';setTimeout(function(){b.textContent='复制全部';b.className='';},1600);}
  function fb(){var a=document.createElement('textarea');a.value=t;a.style.position='fixed';a.style.top='-1000px';document.body.appendChild(a);a.select();try{document.execCommand('copy');ok();}catch(e){b.textContent='复制失败';}document.body.removeChild(a);}
  if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(t).then(ok,fb);}else{fb();}
}
</script>"""


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", text.encode("ascii", "ignore").decode())[:24].strip("-") or "deal"


def share_html(conn: sqlite3.Connection, note: str = "", expand_all: bool = False) -> str:
    """expand_all=True 时所有块展开（长图截图用，避免拍成一片折叠标题）。"""
    city = get_city(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM items WHERE status='active' ORDER BY rank ASC, price ASC")]
    attach_price_stats(conn, rows)
    attach_expiry(rows)
    attach_presence(conn, rows)
    attach_prev_price(conn, rows)
    attach_changes(conn, rows)
    # 未生效条目不上页面：到日由 validate_all 转 active 自然出现
    urgent = [r for r in rows if r.get("days_left") is not None
              and 0 <= r["days_left"] <= EXPIRY_SOON_DAYS]
    urgent.sort(key=lambda r: (r["days_left"], r["price"] if r["price"] is not None else 1e9))
    urgent_ids = {r["id"] for r in urgent}
    bait = sorted([r for r in rows if r["id"] not in urgent_ids and is_bait(r, city)],
                  key=lambda r: (r["price"] if r["price"] is not None else 1e9))
    rest = [r for r in rows if r["id"] not in urgent_ids and not is_bait(r, city)]
    sub_note = note or f"有效 {len(rows)} 条"
    parts = [
        "<!doctype html><html lang=\"zh-CN\" data-canvas-width=\"760\" data-canvas-height=\"1580\"><head><meta charset=\"utf-8\">",
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
        f"<title>{city}薅羊毛日报 {today().isoformat()}</title><style>{SHARE_CSS}</style>{THEME_JS}</head><body><div class=\"wrap\">",
        "<div class=\"topbar\"><button type=\"button\" onclick=\"dealsFoldAll(true)\">全部展开</button>"
        "<button type=\"button\" onclick=\"dealsFoldAll(false)\">全部收起</button>"
        "<button id=\"thbtn\" type=\"button\" onclick=\"dealsToggleTheme()\">浅色</button></div>",
        f"<h1>{city}今日羊毛｜{today().isoformat()}</h1>",
        f"<p class=\"sub\">{html.escape(sub_note)}　价格为团购页到手价，结算页实付为准</p>",
    ]
    copy_lines: list[str] = [f"{city}今日羊毛 {today().isoformat()}（共 {len(rows)} 条有效）", ""]

    # 每日油价：只在当天抓到加油券时出现一格，抓不到就整格不显示（不留空、不报错）
    oil_html, oil_copy = oil_block_html(city, fold=not expand_all)
    if oil_html:
        parts.append(oil_html)
        copy_lines.append(oil_copy)
        copy_lines.append("")

    COLLAPSE_OVER = 5   # 超过 5 条的块默认折叠，点标题展开；长图模式强制全开
    sink: list[str] = parts

    def emit(r: dict, cls: str = "deal", block: str = "") -> None:
        # block 标出条目所在的置顶块：块标题已经说过的事，条目上不再重复标一遍
        price = f"{r['price']:g} 元" if r["price"] is not None else "—"
        disc = f"<span class=\"tag\">{html.escape(r['discount'])}</span>" if r["discount"] else ""
        if is_bait(r, city) and block != "bait":
            disc += "<span class=\"tag\">引流价</span>"
        pnote = price_note(r)
        if pnote:
            pcls = "up" if r.get("hist_is_up") else "low"
            disc += f"<span class=\"tag {pcls}\">{html.escape(pnote)}</span>"
        pn = presence_note(r)
        if pn:
            disc += f"<span class=\"tag\">{html.escape(pn)}</span>"
        if _s(r.get("first_seen"))[:10] == today().isoformat():
            disc += "<span class=\"tag new\">新</span>"
        ct = change_tag(r)
        if ct:
            ccls = "up" if r.get("change_dir") == "up" else ("low" if r.get("change_dir") == "down" else "")
            disc += f"<span class=\"tag {ccls}\">{html.escape(ct)}</span>"
        en = expiry_note(r) if block != "urgent" else ""
        if en:
            disc += f"<span class=\"tag up\">{html.escape(en)}</span>"
        neg = ""
        cx = changed_text(r)
        cxd = f"<div class=\"meta\">原文：{html.escape(cx)}</div>" if cx else ""
        rv = review_note(r)
        rvd = f"<div class=\"rv\">评论：{html.escape(rv)}</div>" if rv else ""
        share = r["share_url"] or ("https://www.douyin.com/search/" + quote(r["poi_name"]))
        # 库里存的多数是 https://www.douyin.com/search/店名 这类搜索页，不能跟着有链接就喊“团购页”
        su = r["share_url"] or ""
        kind = "抖音搜索" if (not su or "/search/" in su) else "团购页"
        link = f"<div class=\"meta\"><a href=\"{html.escape(share)}\" style=\"color:var(--dim)\">{kind} · {html.escape(r['poi_name'])}</a></div>"
        sink.append(
            f"<div class=\"{cls}\" id=\"deal-{html.escape(_slug(r['poi_name']))}\">"
            f"<div class=\"row\"><span class=\"name\">{html.escape(r['poi_name'])}{disc}</span>"
            f"<span class=\"price\">{price}</span></div>"
            f"<div class=\"meta\">{html.escape(r['product'])} · {html.escape(r['address'] or '')}</div>"
            f"<div class=\"meta\">{html.escape(r['conditions'] or '')}</div>{cxd}{rvd}{neg}{link}</div>"
        )
        copy_lines.append(f"{r['poi_name']}｜{r['product']}｜{price}{(' ' + r['discount']) if r['discount'] else ''}{('（' + pnote + '）') if pnote else ''}{('｜' + ct) if ct else ''}｜{r['address'] or ''}")
        if pn:
            copy_lines.append(f"　{pn}")
        if en:
            copy_lines.append(f"　截止 {r['valid_to'] or ''}（{en}）")
        if rv:
            copy_lines.append(f"　评论：{rv}")
        if cx:
            copy_lines.append(f"　原文：{cx}")
        copy_lines.append("")

    def section(title: str, hint: str, items: list, cls: str = "deal",
                block: str = "", copy_label: str = "", open_default: bool = False) -> None:
        """渲染一个块。expand_all=False 时所有块一律套 <details class="fold">，默认收起
        （open_default=True 的那一格除外）；expand_all=True（长图截图）全展开、不出现 details。"""
        nonlocal sink
        sink = []
        if copy_label:
            copy_lines.append(copy_label)
        for r in items:
            emit(r, cls, block)
        body = "".join(sink)
        hint_html = f"<p class=\"hint\">{hint}</p>" if hint else ""
        if expand_all:
            parts.append(f"{title}<span class=\"cnt\">{len(items)} 条</span>{hint_html}{body}")
        else:
            op = " open" if open_default else ""
            parts.append(
                f"<details class=\"fold\"{op}><summary>{title}"
                f"<span class=\"cnt\"><span class=\"t-fold\">{len(items)} 条 · 展开 ▾</span>"
                f"<span class=\"t-unfold\">{len(items)} 条 · 收起 ▴</span></span>"
                f"</summary>{hint_html}{body}</details>")
        sink = parts

    if urgent:
        section(f"<h2 class=\"hot\">快到期 · {EXPIRY_SOON_DAYS} 天内结束</h2>",
                "按截止日排的，越靠前越急。过期平台就下架，券也不会再出现在结算页。",
                urgent, "deal hot", "urgent", "【快到期】")

    if bait:
        section("<h2 class=\"hot\">引流价 · 力度最大先看这里</h2>",
                "1 元档、折到 2.5 折以内的都在这。先看清：限不限单／限量、能不能叠加、是否必须搭配正价消费，这类价通常撑不过两周。",
                bait, "deal hot", "bait", "【引流价·力度最大先看这里】")

    # 其余条目：薅羊毛看"少掏钱"，所以分品类桶、桶内按到手价升序；跨品类不硬比。
    # 面额券单列：到手价接近面额，是买卡不是买货，混进来会把真实低价挤下去。
    vouchers = [r for r in rest if is_voucher(r)]
    goods = [r for r in rest if not is_voucher(r)]
    buckets = group_buckets(goods)
    # 顶部三条取"三个大类各自最便宜的一条"，不按桶名顺序取，否则前三条全被吃喝占满
    TOP_FAMILIES = [("火锅自助", "快餐小吃", "正餐宴请"), ("超市米面油",), ("洗浴汗蒸",)]
    top3 = []
    for fam in TOP_FAMILIES:
        pool = [r for b in fam for r in buckets.get(b, [])]
        if pool:
            top3.append(sort_bucket(pool)[0])
    top_ids = {r["id"] for r in top3}
    if top3:
        section("<h2 class=\"hot\">今日三类最低价</h2>",
                "吃喝、超市、洗浴各一条最便宜的当入口，省得翻。要看别的品类往下找对应的桶。",
                top3, "deal hot", "top", "【今日三类最低价】", open_default=True)
    for name, items in buckets.items():
        items = [r for r in items if r["id"] not in top_ids]
        if not items:
            continue
        section(f"<h2 class=\"plain\">{name} · 按到手价从低到高</h2>",
                "同一品类里到手价越低越靠前；折扣只是标签，用来看这条便宜得真不真。",
                items, "deal", "", f"【{name}·按到手价从低到高】")
    if vouchers:
        vouchers = sorted(vouchers, key=lambda r: (_disc_rank(r), _price_key(r)))
        section("<h2 class=\"plain\">面额券 · 按折扣力度</h2>",
                "这类要先按面额充值／买卡，到手价接近面额（9 折上下），不是商品价，单独放这里，不参与上面的到手价排行。",
                vouchers, "deal voucher", "voucher", "【面额券·按折扣力度】")

    copy_text = "\n".join(copy_lines).strip()
    parts.append(f"<pre id=\"copytext\" style=\"display:none\">{html.escape(copy_text)}</pre>")
    parts.append("<div class=\"foot\">数据来自抖音本地生活团购页，每日更新；价格、库存、活动规则以平台结算页为准。</div></div></body></html>")
    return "\n".join(parts)


# ---- 每日最低油价（独立小库，不进 items 统计） ----------------------
# 口径：抖音在售加油券里折算「每升实付价」最低的那一家，一天一条；挂牌价取自治区
# 发改委最高零售价，用来把优惠力度显出来（挂牌 → 到手 → 省多少）。
# 当天抓不到券就不写行，页面与长图整格不显示——不留空格、不报错。
OIL_PROVINCE = {
    "银川": "宁夏", "吴忠": "宁夏", "中卫": "宁夏", "固原": "宁夏",
    "石嘴山": "宁夏", "灵武": "宁夏", "沧州": "河北", "献县": "河北",
    "任丘": "河北", "泊头": "河北", "天津": "天津", "津南区": "天津",
}
OIL_LITER_DROP = re.compile(r"每升(?:直降|立减|优惠|降)\s*(\d+(?:\.\d+)?)\s*元")
OIL_FULL_REDUCE = re.compile(r"满\s*(\d+(?:\.\d+)?)\s*元?\s*(?:减|立减|返|可用)\s*(\d+(?:\.\d+)?)")
OIL_BUY_FOR = re.compile(r"(\d+(?:\.\d+)?)\s*元?\s*(?:购|买|换|抵)\s*(\d+(?:\.\d+)?)\s*元")
OIL_RATE = re.compile(r"(\d+(?:\.\d+)?)\s*折")
OIL_FACE = re.compile(r"(\d+(?:\.\d+)?)\s*元")
OIL_LITER_PACK = re.compile(r"(\d+(?:\.\d+)?)\s*升")


def oil_db_path(city: str) -> str:
    env = os.environ.get("DEALS_OIL_DB")
    if env:
        return env
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", f"oil-{city_slug(city)}.db")


def _oil_connect(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS oil_daily(
        day TEXT PRIMARY KEY, province TEXT, posted92 REAL, posted95 REAL,
        posted_eff TEXT, posted_src TEXT,
        s92_name TEXT, s92_addr TEXT, s92_pay REAL, s92_coupon TEXT, s92_calc TEXT,
        s95_name TEXT, s95_addr TEXT, s95_pay REAL, s95_coupon TEXT, s95_calc TEXT,
        candidates INTEGER, raw TEXT, fetched_at TEXT)""")
    conn.commit()
    return conn


def _posted_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", "oil-posted.json")


def oil_posted(province: str) -> dict:
    p = _posted_path()
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            return (json.load(f) or {}).get(province, {})
    except Exception:
        return {}


def oil_set_posted(province: str, p92=None, p95=None, eff="", src="") -> dict:
    p = _posted_path()
    data = {}
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f) or {}
        except Exception:
            data = {}
    cur = data.get(province, {})
    rec = {"p92": p92 if p92 is not None else cur.get("p92"),
           "p95": p95 if p95 is not None else cur.get("p95"),
           "eff": eff or cur.get("eff", ""),
           "src": src or cur.get("src", "")}
    data[province] = rec
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return rec


def oil_parse_offer(product, price=None) -> dict:
    """把一张加油券折成「每升实付」系数。kind=rate 时 每升价=挂牌/rate；kind=drop 时 =挂牌-drop。"""
    text = "" if product is None else str(product)
    kind, rate, drop, note = "", None, None, ""
    m = OIL_LITER_DROP.search(text)
    if m:
        kind, drop = "drop", float(m.group(1))
        note = f"每升直降 {drop:g} 元"
    if not kind:
        m = OIL_BUY_FOR.search(text)
        if m and float(m.group(1)) > 0 and float(m.group(2)) > float(m.group(1)):
            a, b = float(m.group(1)), float(m.group(2))
            kind, rate = "rate", b / a
            note = f"按加满 {a:g} 元计"
    if not kind:
        m = OIL_FULL_REDUCE.search(text)
        if m and float(m.group(1)) > float(m.group(2)) > 0:
            a, b = float(m.group(1)), float(m.group(2))
            kind, rate = "rate", a / (a - b)
            note = f"按加满 {a:g} 元计"
    if not kind:
        m = OIL_RATE.search(text)
        if m and 0 < float(m.group(1)) < 10:
            z = float(m.group(1))
            kind, rate = "rate", 10 / z
            note = f"{z:g} 折"
    abs_unit = None
    if not kind and price and float(price) > 0:
        m = OIL_LITER_PACK.search(text)
        if m and float(m.group(1)) > 0:
            unit = float(price) / float(m.group(1))
            if 3 <= unit <= 15:
                abs_unit, kind = round(unit, 2), "abs"
                note = f"{float(price):g} 元买 {float(m.group(1)):g} 升"
    if not kind and price and float(price) > 0:
        faces = [float(x) for x in OIL_FACE.findall(text)]
        if faces:
            face = max(faces)
            if face > float(price):
                kind, rate = "rate", face / float(price)
                note = f"按加满 {face:g} 元计"
    grades = ["92", "95"]
    if "92" in text and "95" not in text:
        grades = ["92"]
    elif "95" in text and "92" not in text:
        grades = ["95"]
    return {"kind": kind, "rate": rate, "drop": drop, "abs": abs_unit, "note": note, "grades": grades}


def oil_compute(items: list[dict], posted: dict) -> dict:
    """在一批加油券里，给 92# / 95# 各挑「每升实付最低」的那一家。"""
    best = {"92": None, "95": None}
    n = 0
    for it in items:
        name = (it.get("poi_name") or it.get("name") or "").strip()
        prod = it.get("product") or it.get("title") or it.get("desc") or ""
        price = it.get("price")
        try:
            price = float(price) if price is not None else None
        except (TypeError, ValueError):
            price = None
        if not name:
            continue
        o = oil_parse_offer(prod, price)
        if not o["kind"]:
            continue
        n += 1
        for g in o["grades"]:
            base = posted.get("p" + g)
            if not base:
                continue
            if o["kind"] == "drop":
                pay = base - o["drop"]
            elif o["kind"] == "abs":
                pay = o["abs"]
            else:
                pay = base / o["rate"]
            pay = round(pay, 2)
            cand = {"name": name, "addr": (it.get("address") or "").strip(),
                    "pay": pay, "coupon": prod, "calc": o["note"]}
            if best[g] is None or pay < best[g]["pay"]:
                best[g] = cand
    return {"best": best, "candidates": n}


def oil_save(city: str, posted: dict, res: dict, raw_items=None, day: str = "") -> dict:
    day = day or today().isoformat()
    prov = OIL_PROVINCE.get(city, "")
    path = oil_db_path(city)
    b = res["best"]
    c = _oil_connect(path)
    c.execute("DELETE FROM oil_daily WHERE day=?", (day,))
    c.execute("""INSERT INTO oil_daily (day, province, posted92, posted95, posted_eff, posted_src,
        s92_name, s92_addr, s92_pay, s92_coupon, s92_calc,
        s95_name, s95_addr, s95_pay, s95_coupon, s95_calc, candidates, raw, fetched_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (day, prov, posted.get("p92"), posted.get("p95"), posted.get("eff", ""),
               posted.get("src", ""),
               (b["92"] or {}).get("name"), (b["92"] or {}).get("addr"), (b["92"] or {}).get("pay"),
               (b["92"] or {}).get("coupon"), (b["92"] or {}).get("calc"),
               (b["95"] or {}).get("name"), (b["95"] or {}).get("addr"), (b["95"] or {}).get("pay"),
               (b["95"] or {}).get("coupon"), (b["95"] or {}).get("calc"),
               res["candidates"], json.dumps(raw_items or [], ensure_ascii=False), now_iso()))
    c.commit()
    c.close()
    return {"db": path, "day": day, "candidates": res["candidates"],
            "have92": bool(b["92"]), "have95": bool(b["95"])}


def oil_today(city: str) -> dict | None:
    """只认当天的行：抓不到就没行，页面整格不显示。"""
    path = oil_db_path(city)
    if not os.path.exists(path):
        return None
    try:
        c = _oil_connect(path)
        r = c.execute("SELECT * FROM oil_daily WHERE day=? LIMIT 1",
                      (today().isoformat(),)).fetchone()
        c.close()
    except Exception:
        return None
    return dict(r) if r else None


def oil_block_html(city: str, fold: bool = True) -> tuple[str, str]:
    """页面顶部那一格；返回 (html, 复制用纯文本)。没有当天数据就返回空串。
    fold=True 时整格包进 <details class="fold oilfold" open>（默认展开）；长图走 fold=False，不留 details。"""
    row = oil_today(city)
    if not row:
        return "", ""
    grades = [(g, row.get("posted" + g), row.get("s%s_pay" % g)) for g in ("92", "95")]
    grades = [(g, b, p) for g, b, p in grades if b and p is not None]
    if not grades:
        return "", ""
    head = min(grades, key=lambda x: x[2])
    body, copy, prev = [], [], None
    for g, base, pay in grades:
        nm = row.get("s%s_name" % g) or ""
        ad = row.get("s%s_addr" % g) or ""
        cp = row.get("s%s_coupon" % g) or ""
        cl = row.get("s%s_calc" % g) or ""
        body.append(
            f"<div class=\"meta\">{g}# 挂牌 {base:g} → 到手 "
            f"<span class=\"save\">{pay:g}</span> 元/升，每升省 {base - pay:.2f}"
            f"（约 {pay / base * 10:.1f} 折）</div>")
        if (nm, ad, cp) != prev:
            body.append(
                f"<div class=\"meta\">{html.escape(nm)}{(' · ' + html.escape(ad)) if ad else ''}"
                f"｜抖音券 {html.escape(cp)}{('（' + html.escape(cl) + '）') if cl else ''} · "
                f"<a href=\"https://www.douyin.com/search/{quote(nm)}\" style=\"color:var(--dim)\">抖音搜索</a></div>")
            prev = (nm, ad, cp)
        copy.append(f"今日最低油价｜{g}# 挂牌 {base:g} → 到手 {pay:g} 元/升（省 {base - pay:.2f}，"
                    f"约 {pay / base * 10:.1f} 折）｜{nm}{('（' + ad + '）') if ad else ''}｜抖音券 {cp}")
    eff = row.get("posted_eff") or ""
    tip = ("<div class=\"tip\">抖音在售券折算的每升实付，不是全城最低价；"
           f"挂牌价取自治区发改委最高零售价{('，' + html.escape(eff) + ' 起执行') if eff else ''}。</div>")
    inner = "".join(body) + tip
    if fold:
        # 折叠态：标题与「到手价」都搬到 summary 上，卡片体里不再重复一遍
        out = (f"<details class=\"fold oilfold\" open><summary>"
               f"<span class=\"oilk\">今日最低油价</span>"
               f"<span class=\"oilp\"><span class=\"t-fold\">{head[2]:g} 元/升 · 展开 ▾</span>"
               f"<span class=\"t-unfold\">{head[2]:g} 元/升 · 收起 ▴</span></span>"
               f"</summary><div class=\"oil\">{inner}</div></details>")
        return out, "\n".join(copy)
    out = (f"<div class=\"oil\"><div class=\"row\"><span class=\"name\">今日最低油价</span>"
           f"<span class=\"price\">{head[2]:g} 元/升</span></div>{inner}</div>")
    return out, "\n".join(copy)


def oil_block_md(city: str) -> str:
    row = oil_today(city)
    if not row:
        return ""
    out = []
    for g in ("92", "95"):
        base, pay = row.get("posted" + g), row.get("s%s_pay" % g)
        if not base or pay is None:
            continue
        out.append(f"- **今日最低油价 {g}#**：挂牌 {base:g} → 到手 {pay:g} 元/升"
                   f"（每升省 {base - pay:.2f}，约 {pay / base * 10:.1f} 折）"
                   f"｜{row.get('s%s_name' % g) or ''}｜{row.get('s%s_coupon' % g) or ''}")
    return "\n".join(out)
