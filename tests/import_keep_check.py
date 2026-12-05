#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""import 空表保护自检。

背景：云端 price_history 长期是 0 行，电脑端有回填历史。用 export/import 做两端同步时，
源文件里空着的表会把目标库的数据整表清掉（银川 110 行历史就是这样被清零的）。

约定：replace 时，源里为空、目标里有数据的表 → 保留目标数据，并在 kept_from_target 里报出来；
要真清空必须显式 --no-keep-empty。
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEALS = os.path.join(ROOT, "skill", "deals-wool", "scripts", "deals.py")
PY = sys.executable

ITEMS = {"items": [{
    "id": "t1:1", "poi_name": "自检火锅店", "product": "自检双人餐",
    "price": 49.9, "city": "银川",
}]}


def run(*args):
    r = subprocess.run([PY, DEALS, *args], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr)
        raise SystemExit(f"命令失败: {' '.join(args)}")
    return r.stdout


def ph(db):
    c = sqlite3.connect(db)
    n = c.execute("select count(*) from price_history").fetchone()[0]
    c.close()
    return n


def last_json(out):
    return json.loads(out.strip().splitlines()[-1])


def main():
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "t.db")
        items = os.path.join(td, "i.json")
        dump = os.path.join(td, "d.json")
        with open(items, "w", encoding="utf-8") as f:
            json.dump(ITEMS, f, ensure_ascii=False)

        run("ingest", "--db", db, "--city", "银川", "--items", items)
        n0 = ph(db)
        assert n0 > 0, "首次采集没有写价格流水，用例不成立"

        run("export", "--db", db, "--city", "银川", "--out", dump)
        with open(dump, encoding="utf-8") as f:
            d = json.load(f)
        d["tables"]["price_history"] = []   # 模拟“源端没有历史”
        with open(dump, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)

        res = last_json(run("import", "--db", db, "--city", "银川", "--from", dump, "--mode", "replace"))
        assert "price_history" in res.get("kept_from_target", []), f"没有报告保留：{res}"
        assert ph(db) == n0, f"历史被清掉了：{ph(db)} != {n0}"

        res = last_json(run("import", "--db", db, "--city", "银川", "--from", dump,
                            "--mode", "replace", "--no-keep-empty"))
        assert ph(db) == 0, "显式 --no-keep-empty 没生效"

    print("import 空表保护自检通过")


if __name__ == "__main__":
    main()
