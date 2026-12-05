#!/usr/bin/env python3
"""地名解析自检：任意地级/县级地名都能落到一个库，历史 12 城库名不变。"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skill", "deals-wool", "scripts"))
import store  # noqa: E402

fails = []


def check(cond, msg):
    print(("  ok  " if cond else "  FAIL") + "  " + msg)
    if not cond:
        fails.append(msg)


if not store._regions():
    print("跳过：没有 regions.db（先跑 tools/build_regions.py）")
    raise SystemExit(0)

# 1) 历史 12 城库名一刻都不能变，否则旧库全部失联
for name, slug in [("银川", "yinchuan"), ("吴忠", "wuzhong"), ("中卫", "zhongwei"),
                   ("固原", "guyuan"), ("石嘴山", "shizuishan"), ("沧州", "cangzhou"),
                   ("献县", "xianxian"), ("任丘", "renqiu"), ("泊头", "botou"),
                   ("天津", "tianjin"), ("津南区", "jinnan"), ("灵武", "lingwu")]:
    check(store.city_slug(name) == slug, "%s → %s 不变" % (name, slug))

# 2) 带"市/地区"后缀也要落到同一个库
check(store.city_slug("银川市") == "yinchuan", "银川市 → yinchuan（去后缀）")
check(store.city_slug("中卫市") == "zhongwei", "中卫市 → zhongwei")

# 3) 表里没有的地名，库名由 adcode 决定；县级默认并入所属地级市
check(store.city_slug("兴庆区") == "yinchuan", "兴庆区 → 并入银川库 yinchuan")
check(store.city_slug("银川市兴庆区") == "yinchuan", "银川市兴庆区 → yinchuan")
check(store.city_slug("东莞市") == "441900", "东莞市 → 441900（不设区地级市）")
check(store.city_slug("济源市") == "419001", "济源市 → 419001（父级是虚拟节点，不并库）")
check(store.city_slug("石家庄高新技术产业开发区") == "130171", "石家庄高新区 → 130171（功能区不并库）")
check(store.city_slug("宁夏回族自治区") == "640000", "省名 → 640000（不崩）")

# 3b) 显式要求独立建库时，区县用自己的 adcode
store.CARVE_DISTRICT = True
check(store.city_slug("兴庆区") == "640104", "--carve 时 兴庆区 → 640104 独立库")
store.CARVE_DISTRICT = False
check(store.city_slug("兴庆区") == "yinchuan", "关掉 --carve 又回到 yinchuan")

# 4) 同名/连写要能消歧
check(len(store.region_lookup("鼓楼区")) == 4, "鼓楼区 单独给 4 个候选")
u = store.region_lookup("徐州鼓楼区")
check(len(u) == 1 and u[0]["adcode"] == "320302", "徐州鼓楼区 → 320302（连写消歧）")
n = store.region_lookup("宁夏银川")
check(len(n) == 1 and n[0]["adcode"] == "640100", "宁夏银川 → 640100")
check(store.region_lookup("银川") and store.region_lookup("银川")[0]["adcode"] == "640100",
      "银川 精确命中 640100")

# 4b) 直辖市的区并入整个市，不拆碎库；省直辖县级市仍独立
check(store.city_slug("东城区") == "beijing", "东城区 → beijing（并入北京）")
check(store.city_slug("浦东新区") == "shanghai", "浦东新区 → shanghai")
check(store.city_slug("渝中区") == "chongqing", "渝中区 → chongqing")
check(store.city_slug("石河子市") == "659001", "石河子市 → 659001（兵团市独立）")
check(store.city_slug("仙桃市") == "429004", "仙桃市 → 429004（省直辖独立）")

# 5) 完全对不上的输入不许抛异常
s = store.city_slug("阿斯哈图石林")
check(isinstance(s, str) and s, "未知名有兜底 slug，不抛异常（%s）" % s)

# 6) 库路径跟着 slug 走（独立建库时必须落到 adcode）
store.CARVE_DISTRICT = True
check(store.city_slug("兴庆区") == "640104", "--carve 下可直接拼出 deals-640104.db")
store.CARVE_DISTRICT = False

print("地名解析自检全部通过" if not fails else "地名解析自检失败 %d 项" % len(fails))
raise SystemExit(1 if fails else 0)
