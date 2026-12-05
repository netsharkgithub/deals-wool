#!/usr/bin/env python3
"""用公开行政区划数据集构建全国基础单位索引（regions.db）。

层级到县级：省 31 / 地 342（含 8 个虚拟节点）/ 县级 2978（其中功能区 124）：
正式基础单位 = 31 + 334 + 2854 = 3219。

规则（别改）：
- 县级 adcode 后两位落在 71-80 的是开发区、管理区、园区等非正式功能区，
  kind='dev'、formal=0，保留索引但默认不当"城市"候选。
- 直辖市的"市辖区"、各省的"省直辖县级行政区划"是虚拟地节点：kind='virtual'，
  formal=0，用来保持父子层级完整，不当作独立城市。
- slug 用 adcode（全国唯一）；已知有库的城市额外给 db_slug（拼音），其余留空，
  按需建库时用 adcode 命名。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sqlite3
import urllib.request
from collections import defaultdict

BASE = ("https://raw.githubusercontent.com/modood/"
        "Administrative-divisions-of-China/master/dist/")
FILES = {"provinces": "provinces.csv", "cities": "cities.csv", "areas": "areas.csv"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS regions (
    adcode   TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    level    INTEGER NOT NULL,          -- 1 省 2 地 3 县
    parent   TEXT,                      -- 上级 adcode
    kind     TEXT,                      -- province/city/virtual/district/county/county_city/dev
    formal   INTEGER NOT NULL DEFAULT 1, -- 1 正式区划 0 虚拟节点/功能区
    slug     TEXT,
    db_slug  TEXT,                      -- 已有城市库的拼音，如 yinchuan
    alias    TEXT,
    lat      REAL,
    lng      REAL,
    updated  TEXT
);
CREATE INDEX IF NOT EXISTS idx_regions_parent ON regions(parent);
CREATE INDEX IF NOT EXISTS idx_regions_name   ON regions(name);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

# 已经有库的城市，保留原来的人读 slug，别让历史库找不到
KNOWN_DB = {
    "640100": "yinchuan", "640300": "wuzhong", "640500": "zhongwei",
    "640400": "guyuan", "640200": "shizuishan", "640181": "lingwu",
    "130000": "cangzhou", "130900": "cangzhou", "130929": "xianxian",
    "130982": "renqiu", "130981": "botou",
    "110000": "beijing", "120000": "tianjin", "120112": "jinnan",
    "310000": "shanghai", "500000": "chongqing",
}


def fetch(name: str, cache: str) -> list[dict]:
    path = os.path.join(cache, FILES[name])
    if not os.path.exists(path):
        os.makedirs(cache, exist_ok=True)
        with urllib.request.urlopen(BASE + FILES[name], timeout=30) as r:
            open(path, "wb").write(r.read())
    return list(csv.DictReader(open(path, encoding="utf-8")))


def pad(code: str) -> str:
    """把 2 位省、4 位地补成 6 位标准 adcode，跟定位接口返回的格式对齐。"""
    code = code.strip()
    return {2: code + "0000", 4: code + "00", 6: code}.get(len(code), code)


def tail_code(adcode: str) -> int:
    return int(adcode[-2:]) if adcode[-2:].isdigit() else 99


def kind_of_county(name: str, adcode: str) -> tuple[str, int]:
    if 71 <= tail_code(adcode) <= 80:
        return "dev", 0
    if name.endswith("市"):
        return "county_city", 1
    if name.endswith("区"):
        return "district", 1
    return "county", 1


def build(db_path: str, cache: str, updated: str) -> dict:
    P, C, A = fetch("provinces", cache), fetch("cities", cache), fetch("areas", cache)
    rows: list[tuple] = []
    city_codes = {pad(c["code"]): c["name"] for c in C}
    skipped_direct = []  # 东莞/中山/儋州这类不设区的地级市，县级行是它的占位，跳过
    for p in P:
        pc = pad(p["code"])
        rows.append((pc, p["name"], 1, None, "province", 1,
                     pc, KNOWN_DB.get(pc), None, None, None, updated))
    for c in C:
        name = c["name"]
        virtual = (("市辖区" in name) or ("省直辖" in name)
                   or ("自治区直辖" in name) or name == "县")
        cc = pad(c["code"])
        rows.append((cc, name, 2, pad(c["provinceCode"]),
                     "virtual" if virtual else "city", 0 if virtual else 1,
                     cc, KNOWN_DB.get(cc), None, None, None, updated))
    for a in A:
        ac = pad(a["code"])
        if ac in city_codes:            # 不设区的地级市：只认地级行
            skipped_direct.append((ac, a["name"]))
            continue
        k, formal = kind_of_county(a["name"], a["code"])
        rows.append((ac, a["name"], 3, pad(a["cityCode"]), k, formal,
                     ac, KNOWN_DB.get(ac), None, None, None, updated))

    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    conn.executemany("INSERT OR REPLACE INTO regions (adcode,name,level,parent,kind,"
                     "formal,slug,db_slug,alias,lat,lng,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     rows)
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('built_at', ?)", (updated,))
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('source', ?)", (BASE,))
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('skipped_direct_cities', ?)",
                 (json.dumps(skipped_direct, ensure_ascii=False),))
    conn.commit()

    # 逐省汇总：给"每补一块就看得见"的进度用
    by_prov = defaultdict(lambda: {"province": "", "cities": 0, "virtual": 0,
                                   "counties": 0, "dev": 0, "first_county": ""})
    for code, name, level, parent, kind, formal, *_ in rows:
        if level == 1:
            by_prov[code]["province"] = name
    for code, name, level, parent, kind, formal, *_ in rows:
        if level == 2:
            d = by_prov[parent]
            if formal:
                d["cities"] += 1
            else:
                d["virtual"] += 1
    for code, name, level, parent, kind, formal, *_ in rows:
        if level == 3:
            d = by_prov[pad(code[:2])]
            if formal:
                d["counties"] += 1
                if d["first_county"] == "":
                    d["first_county"] = name
            else:
                d["dev"] += 1
    total = {"regions": len(rows),
             "formal": sum(1 for r in rows if r[5]),
             "province": sum(1 for r in rows if r[2] == 1),
             "city": sum(1 for r in rows if r[2] == 2 and r[5]),
             "county_formal": sum(1 for r in rows if r[2] == 3 and r[5]),
             "dev": sum(1 for r in rows if r[2] == 3 and not r[5]),
             "virtual": sum(1 for r in rows if r[2] == 2 and not r[5])}
    conn.close()
    return {"total": total, "provinces": dict(sorted(by_prov.items())),
            "skipped_direct": skipped_direct}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                 "..", "skill", "deals-wool", "data", "regions.db"))
    ap.add_argument("--cache", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                    "..", ".regions_cache"))
    ap.add_argument("--updated", default="2026-12-06")
    ap.add_argument("--json", action="store_true", help="只输出汇总 JSON")
    a = ap.parse_args()
    rep = build(os.path.abspath(a.db), os.path.abspath(a.cache), a.updated)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(rep["total"], ensure_ascii=False))
        print("不设区地级市（县级占位已跳过）：" +
              "、".join(f"{n}({c})" for c, n in rep["skipped_direct"]))
        for code, d in rep["provinces"].items():
            print(f"{code} {d['province']}：地级 {d['cities']}（虚拟 {d['virtual']}）"
                  f" 县级 {d['counties']}（功能区 {d['dev']}） 例：{d['first_county']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
