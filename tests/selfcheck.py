#!/usr/bin/env python3
"""自检：种子 → 当日比对排序 → 过期剔除，外加 MCP 协议握手。"""

import json
import os
import subprocess
import sys
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import store  # noqa: E402

SEED_FILE = os.path.join(ROOT, "seed", "deals_seed_yinchuan_2026-12-05.json")


def load_seed():
    with open(SEED_FILE, encoding="utf-8") as f:
        return json.load(f)["items"]


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


def main():
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "deals.db")
    conn = store.connect(db)
    items = load_seed()

    # 1. 落种子
    s = store.seed(conn, items, "baseline")
    check("seed 写入条目数", s["item_count"] == len(items), f"{s['item_count']}/{len(items)}")

    # 2. 当日完全一致 → 全部 unchanged，pending 两条未生效
    r1 = store.ingest(conn, items, date(2026, 12, 5))
    check("同数据 new=0", r1["stats"]["new"] == 0, str(r1["stats"]))
    check("同数据 changed=0", r1["stats"]["changed"] == 0, str(r1["stats"]))
    check("未生效进入 pending", r1["stats"]["pending_not_started"] == 2, str(r1["stats"]))
    check("pending 含九龙", any("九龙" in p["poi_name"] for p in r1["pending"]))

    # 3. 当日出现新条目 + 降价 + 已过期条目
    today_items = json.loads(json.dumps(items))
    for it in today_items:
        if it["poi_name"] == "宁味佳宴":
            it["price"] = 24.9
            it["discount"] = "1.4折"
    today_items.append({"id": "h:malaliang", "category": "餐饮", "poi_name": "马安良辣子牛肉面",
                        "address": "金凤区福州街", "product": "干拌牛肉面", "price": 13.8,
                        "discount": "8折", "saving": 3.2, "conditions": "免预约"})
    today_items.append({"id": "h:expired-test", "category": "餐饮", "poi_name": "测试过期店",
                        "address": "—", "product": "双人餐", "price": 9.9,
                        "valid_to": "2026-12-04", "conditions": "—"})
    today_items.append({"id": "h:future-test", "category": "亲子", "poi_name": "测试未生效店",
                        "address": "—", "product": "亲子票", "price": 12.9,
                        "valid_from": "2026-12-20", "conditions": "—"})

    r2 = store.ingest(conn, today_items, date(2026, 12, 5))
    check("新增识别", r2["stats"]["new"] == 1, str(r2["stats"]))          # 马安良（有效）
    check("新增未生效单独计入", r2["stats"]["pending_not_started"] == 3, str(r2["stats"]))
    check("变动识别", r2["stats"]["changed"] == 1, str(r2["stats"]))      # 宁味佳宴降价
    check("过期剔除", r2["stats"]["expired_removed"] == 1, str(r2["stats"]))
    check("过期条目不在清单", all("测试过期店" not in i["poi_name"] for i in r2["items"]))
    check("未生效不在清单", all("测试未生效店" not in i["poi_name"] for i in r2["items"]))
    check("未生效进 pending", any("测试未生效店" in p["poi_name"] for p in r2["pending"]))

    # 4. 排序：新增/变动在前，未变动在后；同档按价格升序
    ranks = [i["rank"] for i in r2["items"]]
    check("排序单调不减", ranks == sorted(ranks), str(ranks))
    head = r2["items"][: r2["stats"]["new"] + r2["stats"]["changed"]]
    check("头部都是 new/changed", all(i["rank"] in (0, 1) for i in head), str([i["rank_label"] for i in head]))
    check("同档价格升序", [i["price"] for i in r2["items"] if i["rank"] == 0] ==
          sorted([i["price"] for i in r2["items"] if i["rank"] == 0]))

    # 5. 变动明细
    changed = [i for i in r2["items"] if str(i["rank_label"]).startswith("changed")][0]
    check("变动记录价格差", "26.9" in changed["delta"] and "24.9" in changed["delta"], changed["delta"])

    # 6. 再跑一次同样的当日数据 → 仍按“与种子比”判定，证明 ingest 不覆盖种子
    r3 = store.ingest(conn, today_items, date(2026, 12, 5))
    check("种子不被覆盖", r3["stats"]["new"] == 1 and r3["stats"]["changed"] == 1, str(r3["stats"])
          + "（new/changed 复现说明基线未变）")

    # 7. validate 接口
    v = store.validate_all(conn, date(2026, 12, 5))
    check("validate 有过期条目", len(v["expired"]) >= 1, str(len(v["expired"])))

    # 8. Markdown 日报
    md = store.report_markdown(conn)
    check("日报含价格清单", "按到手价从低到高" in md)
    check("日报不再按新增/常驻切块", "今日新增" not in md and "与种子一致" not in md)
    conn.close()

    # 8.1 多城市：城市 slug、按城市建库、冷启动不标新增
    check("城市 slug 映射", (store.city_slug("银川"), store.city_slug("吴忠"), store.city_slug("中卫市"))
          == ("yinchuan", "wuzhong", "zhongwei"))
    conn2 = store.connect(db)
    check("城市名写库", store.get_city(conn2) == "银川", store.get_city(conn2))
    check("日报标题带城市", store.report_markdown(conn2).startswith("# 银川"), store.report_markdown(conn2)[:12])
    conn2.close()
    cold_db = os.path.join(tmp, "cold.db")
    cold = store.connect(cold_db)
    store.set_city(cold, "吴忠")
    r4 = store.ingest(cold, [{"id": "cold1", "poi_name": "冷启动测试店", "product": "套餐",
                              "price": 8.8, "address": "利通区"}], date(2026, 12, 5))
    check("冷启动记为基线", r4["stats"]["baseline"] == 1 and r4["stats"]["new"] == 0, str(r4["stats"]))
    cold.close()

    # 9. MCP 协议握手
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py"), "--db", db],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    def rpc(obj):
        proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
    check("initialize 返回 serverInfo", init["result"]["serverInfo"]["name"] == "deals-wool-mcp")
    tl = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in tl["result"]["tools"]]
    check("工具齐全", names == ["seed", "ingest", "validate", "list", "report"], str(names))
    call = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "list", "arguments": {"limit": 5}}})
    check("tools/call 可用", "content" in call["result"] and not call["result"]["isError"],
          call["result"]["content"][0]["text"][:80])
    proc.stdin.close()
    proc.terminate()
    print("\n自检全部通过")


if __name__ == "__main__":
    main()
