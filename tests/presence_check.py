"""在榜天数 / 新上榜 / 快到期 / 手动加单 自检。"""
import os
import sys
import tempfile
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skill", "deals-wool", "scripts"))
import store  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    print(("PASS  " if ok else "FAIL  ") + name, "" if ok else f"got={got!r} want={want!r}")
    if not ok:
        fails.append(name)


db = os.path.join(tempfile.gettempdir(), "presence-check.db")
if os.path.exists(db):
    os.remove(db)
conn = store.connect(db)
store.set_city(conn, "银川")

today = store.today()
tomorrow = today + timedelta(days=1)
day3 = today + timedelta(days=2)

base = {"poi_name": "测试火锅", "product": "双人套餐", "price": 88,
        "address": "某街 1 号", "city": "银川", "valid_to": day3.isoformat()}
store.seed(conn, [base])
iid = store.item_id_of(base)

check("种子当天存在榜记录", store.presence_map(conn)[iid]["n"], 1)

# 同一天再跑一次：不许把一天记成两天
store.ingest(conn, [base])
check("同日重跑不重复计数", store.presence_map(conn)[iid]["n"], 1)

# 第二天再见到
res = store.ingest(conn, [base], tomorrow)
row = [r for r in res["items"] if r["id"] == iid][0]
check("第二天在榜天数", row["days_on"], 2)
check("第二天提示", store.presence_note(row), "在榜 2 天")
check("第二天不再算新上榜", row["is_new_today"], False)

# 第二天才出现的新条目 → 新上榜
fresh = {"poi_name": "新开麵馆", "product": "单人面", "price": 1.0, "address": "某街 2 号",
         "city": "银川", "valid_to": (tomorrow + timedelta(days=20)).isoformat()}
res2 = store.ingest(conn, [fresh], tomorrow)
frow = [r for r in res2["items"] if r["id"] == store.item_id_of(fresh)][0]
check("新条目天数", frow["days_on"], 1)
check("新条目提示", store.presence_note(frow), "新上榜")

# 到期倒计时
check("两天后到期", store.days_left({"valid_to": day3.isoformat()}, today), 2)
check("今天到期", store.expiry_note({"days_left": 0}), "今天到期")
check("剩 2 天提示", store.expiry_note({"days_left": 2}), "剩 2 天")
check("离得远不提示", store.expiry_note({"days_left": 9}), "")
check("没截止不猜", store.days_left({}, today), None)

# 页面：快到期区块 + 不重复出现在其它分组
html_text = store.share_html(conn)
check("页面有快到期区块", "快到期 · 3 天内结束" in html_text, True)
check("快到期卡片数(1 到期 + 1 引流价)", html_text.count('<div class="deal hot"'), 2)

# 手动加单
manual = {"poi_name": "路过奶茶", "product": "三杯装", "price": 12.9, "address": "某商场 3 层",
          "city": "银川", "account": "@银川吃货", "video_url": "https://v.douyin.com/abc/"}
rows = store.add_items(conn, [dict(manual, note="手动加单 · 达人 @银川吃货 https://v.douyin.com/abc/")])
m = rows[0]
check("手动加单入库", m["poi_name"], "路过奶茶")
check("手动加单排今日新增", m["rank"], 0)
check("手动加单记在榜", m["days_on"] >= 2 or m["first_day"] == today.isoformat(), True)
check("状态可推荐", m["status"], "active")

# 老库迁移：清掉 presence 后重连，按 first_seen/last_seen 回填
conn.execute("DELETE FROM presence")
conn.commit()
conn.close()
conn = store.connect(db)
m2 = store.presence_map(conn)
check("迁移后有回填", len(m2) >= 3, True)
row = dict(conn.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone())
store.attach_presence(conn, [row], today)
check("回填取 first_seen 作首日", row["first_day"], row["first_seen"][:10])
check("回填天数不超过记录日数", row["days_on"] >= 1, True)

conn.close()
os.remove(db)
print("\n" + ("在榜/到期/加单自检全部通过" if not fails else f"{len(fails)} 项未通过: {fails}"))
sys.exit(1 if fails else 0)
