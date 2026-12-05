---
name: deals-wool
description: 本地每日薅羊毛情报（多城市，按城市分库）。先记录种子基线，当日搜索到的条目与种子比对，新增和价格/套餐有变动的排最前，逐条校验活动有效期、过期剔除、未生效单列，剔掉评论区有明确负面事实的条目，并标注新店开业这类引流价；输出到手价与折扣对比，默认以分享短链交付（不附文件）。当用户问“本地/银川/吴忠/中卫哪里便宜”“今天哪家拉面/鸡蛋/洗浴/门票便宜”“薅羊毛”“团购特价”“新店开业 1 元那种”“本周有什么活动”时使用。
---

# 本地薅羊毛日报

把每天的本地生活团购和达人探店信息，做成一条可比较、可追溯的价格流水。核心不是“找得越多越好”，而是**新出现的先看到、过期的别推荐、有坑的先剔掉**。

## 城市

- 每个城市一套库、一套种子，互不共享基线：`data/deals-<slug>.db`、`seeds/deals_seed_<slug>_<日期>.json`。
- 城市名用中文（银川 / 吴忠 / 中卫 / 固原 / 石嘴山 / 灵武 / 天津 / 沧州 / 献县），slug 由 `store.city_slug()` 转拼音；未知城市会退化为拼音 slug，不会报错。
- **判城市顺序**：用户口令里说了地名就照那个城市来 → 否则用默认城市（启动参数/`--city`，默认银川）→ 都不明确时才问一句，绝不静默按定位切城（人可能在银川问吴忠）。
- 不允许一次跑批同时写两个城市的库；要两个城市就分两次跑。
- `deals.py cities` 看现有各城的库、条目数、有效/剔除数（解释器取仓内 `.venv`，见下节）。

## 三个动作

1. **种子**：当天第一次跑，把全量条目写成基线（`seeds/` 里的 JSON）。
2. **比对**：后续每天的抓取结果跟同城种子比，`rank 0` 新增、`rank 1` 有变动（价格、套餐、条件任一变化）、`rank 2` 一致，按 `(rank, price)` 排序。
3. **验有效期**：`valid_to` 过期剔除、`valid_from` 未到进 pending，两者都不进“今日可薅”清单。

**新城市首跑（冷启动）**：库里还没有种子时，`ingest` 会把全部条目记为基线（`rank` 记 2、标签“基线”），不标“新增”，统计里单独给 `baseline` 计数。否则第二天会整城“全变新增”，榜单失真。

**仓里不带种子**：`seeds/` 只有 `.gitkeep` 占位——种子里是真实门店、价格、地址，属于使用者自己的数据，交付物不夹带。第一次跑某城先直接 `ingest` 冷启动；想留基线，把当日 items 按 `seeds/deals_seed_<slug>_<日期>.json` 存好，次日 `init` 就能读。没有种子时 `init` 会报找不到文件，这是预期行为，不要伪造一份假种子。

## 命令

解释器一律用仓内虚拟环境（两端 pip 版本锁在 `requirements.txt`，Windows 是 `.venv/Scripts/python.exe`，Linux 是 `.venv/bin/python`），不要用系统 `python`／`python3`，避免 Pillow 版本漂移导致出图差异。

```powershell
# Windows（本机，项目根 E:\Project\本地薅羊毛MCP）
$py = 'E:\Project\本地薅羊毛MCP\.venv\Scripts\python.exe'
cd E:\Project\本地薅羊毛MCP\skill\deals-wool\scripts
& $py deals.py status --city 银川
```

```bash
# Linux（云主机，项目根 /home/user/Doubao/chats/38458421860230658/deals-mcp）
PY=/home/user/Doubao/chats/38458421860230658/deals-mcp/.venv/bin/python
cd /home/user/Doubao/chats/38458421860230658/deals-mcp/skill/deals-wool/scripts
"$PY" deals.py status --city 银川
```

子命令（两端一致，把 `deals.py` 前的解释器按上面取）：

```
deals.py init --city 银川                    # 建种子基线（读该城最新种子）
deals.py ingest --city 吴忠 --items day.json # 当日入库，出排序清单 + 日报
deals.py list --city 吴忠 --limit 10         # 只看今日有效清单
deals.py validate --city 吴忠                # 重判有效期
deals.py report --city 吴忠                  # 出 Markdown 日报
deals.py share --city 吴忠                   # 出手机可看的分享页 HTML
deals.py status --city 吴忠                  # 库概况
deals.py cities                              # 各城库一览
```

- `--city` 缺省为银川；`--db` 可强制指定库里，`DEALS_DB` 环境变量优先级最高。
- 产物带 slug：`reports/deals-<slug>-YYYY-MM-DD.md`、`reports/share-<slug>-YYYY-MM-DD.html`。

## 条目字段

`poi_name`（门店）、`address`、`category`（餐饮/生鲜/商超/丽人/汽车/亲子/洗浴/景区）、`product`（套餐名）、`price`（团购页到手价）、`discount`、`saving`、`conditions`（使用时段、预约、是否含用品）、`valid_from`、`valid_to`、`purchase_window_days`（“购买后 N 天内可用”）、`note`（月销、质量提醒）、`negative`（明确负面反馈）、`review_score`（评分）、`share_url`（团购直链，有就填）、`city`（城市名）、`id`（poi_id:product_id，缺失时按名称哈希）。

当天数据写成 `{"items":[...]}` 或直接数组都行，`ingest` 负责去重和判定。

## 负面评论剔除

- `negative` 有内容（评论反映实物与描述不符、隐形收费、二次收费、卫生问题、服务缩水等具体事实）→ 状态置 `blocked`，不进清单、不进分享页，只在日报末尾列“因负面反馈剔除”。
- `review_score` < 3.0 → 同样 `blocked`。
- 3.0-4.0 分：保留，但 `note` 里必须写清低分原因（如“评分 3.7，环境一般、用品需自带”），回答里带一句提醒。
- 只凭“感觉不好”不算负面；必须有可指出的具体事实，避免误伤。

## 开业引流价

- 判定：到手价 ≤ 3 元，或折扣 ≤ 2.5 折，都按“开业引流”处理，日报和分享页打【引流价】标签。阈值可按城市覆盖（`store.BAIT_OVERRIDES`），没配就用全局默认；小城物价不同，别一个阈值套所有城市。
- **分享页置顶**：`share` 把全部引流价条目单独抽成第一段「引流价 · 力度最大先看这里」，按到手价升序、卡片高亮（`class="deal hot"`），原分组里去掉不重复；1 元鸭翅、0.99 元青虾这类就是用户最先看到的。回答的第一条结论也优先挑这类，说明便宜到什么程度、要搭配什么。
- 这类条目单独说清三件事：限不限单/限量、限不限时段、能不能叠加、是否必须搭配正价消费。
- 典型坑：1 元鸭翅只给一个、要买满多少才核销；0.99 元青虾是“每单限 1 只”；9.9 元 8 个鸭翅可能是小号翅；开业价常常两周就收回。
- 抓取时优先搜“新店开业”“开业第一波”“爆款福利”“宠粉”这类标题词，能捞出 1 元档。

## 分享链接

- `deals.py share --city X` 生成手机端可读的 HTML，标题带城市，每条带锚点 `#deal-门店`。
- 分享页每条都挂链接：有 `share_url`（团购直链）就用直链；没有时回落到“抖音搜索直达” `https://www.douyin.com/search/<门店名>`，页面标注是“抖音搜索”而不是“团购页”，不假装成商品链接。
- 生成后上传拿短链（`FileBatchUpload` → `aka.doubaocdn.com/s/xxx`），浏览器打开是 `text/html`，可直接转发。短链对 HEAD 请求返回 404 属正常，用 GET 才是 200。
- **交付形态固定为短链**：正文里把 `https://aka.doubaocdn.com/s/xxx` 当纯文本给出（一行、可直接点开或复制转发），不把 `share-*.html` 当附件交付、不调 `present_files` 展示文件卡——文件卡用户拿不到能转发的链接。HTML 只是源文件，留在 `reports/` 即可；只有用户明确要“文件/附件/下载”时才给绝对路径。
- 上传后先自己 GET 一次（`curl -sL -w '%{http_code}'`）确认 200 且页面里能搜到当日门店名，再交付；HEAD 404 不算失效。
- 每城一个页面，各城链接独立；不做多城拼接页（拼接后“今日新增”没有参照系，信息密度也低）。
- **深浅主题**：页面默认跟随系统（`prefers-color-scheme`），右上角有“浅色/深色”开关可手动切，选择存 `localStorage.deals-theme`；告知用户时一句话带过，不用展开。
- **页面不加功能按钮**：手机端豆包 WebView 里剪贴板（`NotAllowedError`）、跨域取图（`Failed to fetch`）、页面长按保存菜单都不可用，所以页面只保留右上角「浅色/深色」主题切换，任何复制/存图/分享按钮都不要加。要图就用 `deals.py shot --compact N` 出服务端长图，直接当图片发聊天。
- **整页长图**：`deals.py shot --city X` 会把同一份页面渲成一张 PNG（宽 1520，整页不截断，底部空白自动裁掉），输出 `reports/share-<slug>-<日期>.png`。
  - 实现：无头 Chromium（`--headless=new`、`--force-dark-mode`、`--force-device-scale-factor=2`）+ Pillow 裁白边；出图时顶栏按钮会被隐掉，静态图里不出现可点的控件。
  - **像素硬限（必守）**：豆包客户端单边超 6000px 的图会被当白图吞掉。`shot_long` 末段已加保险：成图高度 > 5900 自动等比压到 5900；但更该做的是别画那么大。
  - **精选出图（默认做法）**：条数多时用 `deals.py shot --city X --compact 16`——只渲前 N 条（引流价取价格最低 4 条 + 按“今日新增→变价→常驻”、价格升序填满），标题自动写成「精选 N 条 · 全量 M 条见页面」。页面（`share`）永远保持全量，不跟着精编。
  - 实测尺寸参考：N≈12 → 1520×4000；N≈16 → 1520×5080。想再长就减 N，不要靠压缩糊掉字。
  - 浏览器自动探测：先看 `DEALS_CHROME` 环境变量，再 `shutil.which` 找 chromium/chrome；Windows 上兜底扫 `D:\Program\Chrome`、Program Files 下的 Chrome／Edge／EdgeCore、`%LOCALAPPDATA%\ms-playwright\chromium-*`；都没有才报错，不要假装出图。
  - 适合用户要“发群里/发微信/不想点链接”的场景；图片走图片卡片交付，链接版仍保留。
  - **别手工补拍**：手工跑 chromium 容易漏 `--force-dark-mode`（出成白底浅色）或漏顶部留白，一律走 `deals.py shot`。


## 抓取怎么落到字段

- `local_life_search_places`：POI 名称→`poi_name`，地址→`address`，团购套餐名→`product`，到手价→`price`，页面折扣/共省→`discount`/`saving`，“使用与服务说明”整段→`conditions`；其中“最早 X 月 X 日可用”写进 `valid_from`，“购买后 N 天内可用”写进 `purchase_window_days`。
- 分品类搜，别只搜一个词：美食/拉面/快餐、生鲜肉蛋、商超、理发美甲、洗车、亲子、洗浴、景区。每类 5 家上下，够做对比即可。
- `video_search`：找本地推广达人当天/近日的探店视频，`extract_video` 取 ASR 转成文案；到店名、套餐内容、价格三样齐全才算“达标”，记进 `note` 并在回答里单列一段文案。

## 回复规范

- **固定链接分享**：跑完 `share` 上传拿短链，回复正文第一行就是这个可点开的链接，其余只补极短结论，不铺清单、不附 HTML 文件、不用文件卡代替链接。
- 每次都重新 `share` + 上传，链接会变（新短链覆盖交付），所以正文给的必须当次新链，不要复用上一次的旧链。
- 文字只补三样东西：今天最值得下手的 1-3 条（门店 + 到手价）、被负面剔除的几家（一句话原因）、本次是首次采集还是相对种子有新增。
- 除非用户明确要文字版/复制版，否则不列表格、不逐条抄页面内容。


- 先给结论：哪几条值得下手，再说细节；表格里放门店、位置、到手价、力度、使用条件。
- 价格只做客观对比，不写“最低价”“最优惠”这类绝对承诺；结账可能叠券、门店可能调价，要说清以结算页金额为准，但别写成模板式免责话术。
- 每条都要带使用条件；有差评集中的问题（肉少、服务缩水、卫生、二次收费、要求自带用品）必须点出来，不能只报低价。
- 未生效的（如 12-07 起才能用的早场票）单列，不要混进“今天能去”的清单。
- 过期剔除的条目，如果用户问起，说明剔除原因和原有效期。

## 维护

- 种子按城、按周重写（`seeds/deals_seed_<slug>_YYYY-MM-DD.json`，`init` 取该城最新一个），否则“新增”会一直重复出现。
- 这个技能和同仓 MCP 版（项目根的 `server.py`／`store.py`）共用同一套 `store.py` 逻辑与表结构，改字段或判定规则时两边同步；MCP 侧同样按城市选库（`data/deals-<slug>.db`），工具参数可传 `city`。
- 代码只改仓（`E:\Github\本地薅羊毛MCP` 或云端仓副本），改完 `git push`，再跑 `tools/sync-to-deploy`（Windows `.ps1`／Linux `.sh`）覆盖运行目录；库和 `reports/` 不进仓、不参与同步。

