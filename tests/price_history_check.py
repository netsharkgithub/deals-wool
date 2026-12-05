"""价格流水自检：造三天历史，验证"30 天最低"和"较上周涨跌"两个结论。"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skill", "deals-wool", "scripts"))
import store  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    print(("PASS  " if ok else "FAIL  ") + name, "" if ok else f"got={got!r} want={want!r}")
    if not ok:
        fails.append(name)


def back(conn, iid, days, price):
    ts = (datetime.now(store.TZ) - timedelta(days=days)).replace(microsecond=0).isoformat()
    conn.execute("INSERT OR REPLACE INTO price_history (item_id, seen_at, price) VALUES (?,?,?)",
                 (iid, ts, price))


db = os.path.join(tempfile.gettempdir(), "ph-check.db")
if os.path.exists(db):
    os.remove(db)
conn = store.connect(db)
store.set_city(conn, "银川")

item = {"id": "poi-test:1", "poi_name": "测试店", "product": "双人餐",
        "price": 88, "city": "银川", "address": "某街 1 号"}
store.seed(conn, [item])
iid = store.item_id_of(item)

# 第一次只有一条记录：不许喊最低
check("单条记录不判最低", store.price_note({"hist_n": 1, "hist_is_low": False}), "")

# 补两条 8 天前的 168，当前 88 → 应报降价
back(conn, iid, 9, 168)
back(conn, iid, 8, 168)
store.ingest(conn, [item])
stats = store.price_stats(conn)
s = stats[iid]
check("记录条数", s["n"], 4)
check("30 天最低", s["low"], 88)
check("较上周降 80", s["delta"], -80)
row = {"hist_n": s["n"], "hist_is_low": s["is_low"], "hist_delta": s["delta"]}
check("降价结论", store.price_note(row), "近 30 天最低")

# 再涨回 128：应报涨价，且不再是最低
item2 = dict(item, price=128)
store.ingest(conn, [item2])
stats = store.price_stats(conn)
s = stats[iid]
check("涨价后 delta", s["delta"], -40)
check("涨价后不是最低", s["is_low"], False)

# 连续三天同价 88，且历史都高于 88 → 判最低
conn.execute("DELETE FROM price_history WHERE item_id=?", (iid,))
back(conn, iid, 12, 168)
back(conn, iid, 5, 128)
store.ingest(conn, [dict(item, price=88)])
store.ingest(conn, [dict(item, price=88)])
stats = store.price_stats(conn)
s = stats[iid]
check("多条记录判最低", s["is_low"], True)
check("最低结论", store.price_note({"hist_n": s["n"], "hist_is_low": s["is_low"], "hist_delta": s["delta"]}), "近 30 天最低")

# 页面里能看到标签
html_text = store.share_html(conn)
check("页面含价格标签", "近 30 天最低" in html_text, True)

conn.close()
os.remove(db)
print("\n" + ("价格流水自检全部通过" if not fails else f"{len(fails)} 项未通过: {fails}"))
sys.exit(1 if fails else 0)
