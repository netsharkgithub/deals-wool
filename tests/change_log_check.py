#!/usr/bin/env python3
"""变更流水自检：入库覆盖前记下旧值，能还原“原文 → 改后文”。"""

import os
import sys
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "skill", "deals-wool", "scripts"))
import store  # noqa: E402


def check(name, cond, detail=""):
    print(("  ok  " if cond else "  FAIL") + "  " + name + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


def main():
    tmp = tempfile.mkdtemp()
    conn = store.connect(os.path.join(tmp, "t.db"))
    base = {
        "id": "test:1", "city": "银川", "poi_name": "测试店",
        "product": "早餐（30-40种）", "price": 9.8, "origin_price": 12.8,
        "discount": "7.7折", "conditions": "免预约", "address": "金凤区测试路1号",
        "valid_from": "", "valid_to": "", "review_score": 4.5,
        "note": "", "negative": "", "share_url": "",
    }
    store.seed(conn, [dict(base)], "基线")
    n = conn.execute("SELECT COUNT(*) c FROM change_log").fetchone()["c"]
    check("落基线时不记变更", n == 0, str(n))

    r1 = store.ingest(conn, [dict(base)], date(2026, 12, 6))
    n = conn.execute("SELECT COUNT(*) c FROM change_log").fetchone()["c"]
    check("同数据入库不记变更", n == 0, str(n))

    mod = dict(base)
    mod["product"] = "早餐（中式家常：鸡蛋、面点）"
    mod["price"] = 11.8
    r2 = store.ingest(conn, [mod], date(2026, 12, 7))
    check("识别为变动", r2["stats"]["changed"] == 1, str(r2["stats"]))

    rows = [dict(r) for r in conn.execute(
        "SELECT field, old_val, new_val FROM change_log ORDER BY rowid")]
    fields = {r["field"] for r in rows}
    check("记下标题与到手价两个字段", {"product", "price"} <= fields, str(fields))
    prod = [r for r in rows if r["field"] == "product"][0]
    check("标题原文保留", prod["old_val"] == "早餐（30-40种）", prod["old_val"])
    check("标题改后文保留", prod["new_val"] == "早餐（中式家常：鸡蛋、面点）", prod["new_val"])
    price = [r for r in rows if r["field"] == "price"][0]
    check("价格旧值保留", price["old_val"] == "9.8", price["old_val"])
    check("价格新值保留", price["new_val"] == "11.8", price["new_val"])

    d = store.list_active(conn, 10)
    changed = [i for i in d["items"] if i["rank"] == 1][0]
    txt = store.changed_text(changed)
    check("命令行能拼出原→改", "标题「早餐（30-40种）」→「早餐（中式家常：鸡蛋、面点）」" in txt, txt)
    check("价格写成旧→新带涨字", "到手价 9.8 → 11.8（涨 2 元）" in txt, txt)

    md = store.report_markdown(conn)
    check("日报含原文行", "原文：标题「早餐（30-40种）」" in md, "")
    html = store.share_html(conn)
    check("页面含原文行", "原文：标题「早餐（30-40种）」" in html, "")

    rv = store.review_note({"note": "评分4.2；个别差评提到西瓜偏酸；只开到 14:30",
                            "review_score": 4.2, "negative": ""})
    check("评论提示剥掉引导词", "评论提及：西瓜偏酸" in rv, rv)
    check("评论提示只陈述不下结论", "别去" not in rv and "风险" not in rv and "坑" not in rv, rv)

    print("变更流水自检全部通过")


main()
