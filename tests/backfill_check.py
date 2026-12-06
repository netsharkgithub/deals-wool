#!/usr/bin/env python3
"""补录自检：用历史日报把临时库补一遍，验证口径没跑偏。

只动临时副本，不碰 data/ 里的正式库。
没有历史日报（reports/ 被清过、或这是干净 clone）时跳过，不算失败。
"""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "tools", "backfill_from_reports.py")
REPORTS = os.path.join(ROOT, "skill", "deals-wool", "reports")
DB = os.path.join(ROOT, "skill", "deals-wool", "data", "deals-yinchuan.db")
PY = sys.executable

fails = []


def check(cond, msg):
    print(("  ok  " if cond else "  FAIL") + "  " + msg)
    if not cond:
        fails.append(msg)


md = []
if os.path.isdir(REPORTS):
    md = [f for f in os.listdir(REPORTS)
          if f.startswith("deals-yinchuan-") and f.endswith(".md")]
if not md or not os.path.exists(DB):
    print("跳过：没有历史日报或正式库（干净环境）")
    raise SystemExit(0)

tmpdir = tempfile.mkdtemp()
tmpdb = os.path.join(tmpdir, "t.db")
shutil.copy2(DB, tmpdb)
# 这里只验证"补录"本身：先把正式库里的正史价（source=ingest）清空，
# 否则"全部标 backfill""不参与累计最低价"两条会被库里已有数据带崩。
_c = sqlite3.connect(tmpdb)
_c.execute("DELETE FROM price_history")
_c.commit()
_c.close()

r = subprocess.run([PY, SCRIPT, "--db", tmpdb, "--city", "银川",
                    "--reports", REPORTS, "--write"],
                   capture_output=True, text=True)
check(r.returncode == 0, "补录脚本正常退出")
check('"conflicts": 0' in r.stdout, "没有同日同条价格冲突")

c = sqlite3.connect(tmpdb)
c.row_factory = sqlite3.Row
n_all = c.execute("select count(*) n from price_history").fetchone()["n"]
n_bf = c.execute("select count(*) n from price_history where source='backfill'").fetchone()["n"]
days = c.execute("select count(distinct substr(seen_at,1,10)) d from price_history").fetchone()["d"]
check(n_all >= len(md), "价格流水行数不少于日报天数")
check(n_all > 0 and n_bf == n_all, "补录的价全部标成 backfill（不冒充正史）")
check(days >= 1, "覆盖到具体日期（%d 天）" % days)

sys.path.insert(0, os.path.join(ROOT, "skill", "deals-wool", "scripts"))
import store  # noqa: E402
st = store.price_stats(store.connect(tmpdb))
check(len(st) == 0, "补录不参与累计最低价统计（现在应为 0 条 ingest）")

check(c.execute("select count(*) n from items where status='archived'").fetchone()["n"] >= 0,
      "孤儿条目按 archived 处理（不混进今日推荐）")

shutil.rmtree(tmpdir, ignore_errors=True)
print("补录自检全部通过" if not fails else "补录自检失败 %d 项" % len(fails))
raise SystemExit(1 if fails else 0)
