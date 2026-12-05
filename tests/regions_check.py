#!/usr/bin/env python3
"""全国基础单位索引自检：层级、adcode 规范、已知城市可解析。

只读 regions.db，不改任何库。
生成前先跑 tools/build_regions.py。
"""
import os
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "..", "skill", "deals-wool", "data", "regions.db")
fails = []


def check(cond, msg):
    print(("  ok  " if cond else "  FAIL") + "  " + msg)
    if not cond:
        fails.append(msg)


if not os.path.exists(DB):
    print("跳过：没有 regions.db（先跑 tools/build_regions.py）")
    raise SystemExit(0)

c = sqlite3.connect(DB)
q = lambda s, *a: c.execute(s, a).fetchone()[0]


check(q("select count(*) from regions") == 3348, "总行 3348（31 省 + 342 地 + 2975 县含功能区）")
check(q("select count(*) from regions where formal=1") == 3215, "正式基础单位 3215")
check(q("select count(*) from regions where level=1") == 31, "省级 31")
check(q("select count(*) from regions where level=2 and formal=1") == 333, "实体地级 333")
check(q("select count(*) from regions where level=3 and formal=1") == 2851, "正式县级 2851")
check(q("select count(*) from regions where level=3 and formal=0") == 124, "功能区 124（标 dev，不当城市）")
check(q("select count(*) from regions where adcode in ('441900','442000','460400') and level=2") == 3,
      "东莞/中山/儋州 只留地级行（不设区地级市）")

# 6 位 adcode，全部可被 2 位/4 位前缀检索到
check(q("select count(*) from regions where length(adcode)<>6") == 0, "adcode 全为 6 位")
bad_parent = q("select count(*) from regions r where parent is not null and not exists "
               "(select 1 from regions p where p.adcode=r.parent)")
check(bad_parent == 0, "父级引用全部可解析（悬空 0 条）")

# 银川一棵树：省→市→县区
tree = c.execute("select adcode,name,level,formal from regions where adcode in "
                 "('640000','640100','640104') order by level").fetchall()
check(len(tree) == 3 and tree[-1][1] == "兴庆区", "银川→兴庆区 三级串得起来")
check(c.execute("select parent from regions where name='兴庆区'").fetchone()[0] == "640100",
      "兴庆区挂在银川市 640100")

# 同名县必须靠 adcode 区分
dup = q("select count(*) from (select name,count(*) n from regions where level=3 "
        "group by name having n>1)")
check(dup >= 20, "同名县存在（%d 组），靠 adcode 区分" % dup)
check(q("select count(*) from regions where name='鼓楼区' and level=3") == 4, "鼓楼区 4 处不冲突")

# 已有城市库能通过 db_slug 找到
for name, slug in [("银川市", "yinchuan"), ("天津市", "tianjin"), ("献县", "xianxian")]:
    check(c.execute("select db_slug from regions where name=?", (name,)).fetchone()[0] == slug,
          "%s → %s" % (name, slug))

# 直辖市：虚拟地级节点保留，县级挂在它下面
check(q("select formal from regions where adcode='110100'") == 0, "北京 110100 是虚拟节点")
check(q("select formal from regions where adcode='500200'") == 0, "重庆 500200「县」也是虚拟节点")
check(q("select count(*) from regions where parent='110100'") == 16, "北京下 16 个区")

c.close()
print("基础单位自检全部通过" if not fails else "基础单位自检失败 %d 项" % len(fails))
raise SystemExit(1 if fails else 0)
