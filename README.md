# 本地薅羊毛 · deals-wool

把每天抓到的本地生活团购，做成一条**可比较、可追溯的价格流水**：哪些是今天新冒出来的、哪些快到期了、哪些比上周便宜、哪些该按负面评论剔掉。

Windows 本机与 Linux 云主机跑同一套代码（同一个 GitHub 仓），各自持有自己的库。

## 两个位置

- 源码仓：`E:\Github\本地薅羊毛MCP`（git，远端 `https://github.com/netsharkgithub/deals-wool`，main）
- 运行目录：`E:\Project\本地薅羊毛MCP`（MCP 配置与定时任务指向这里，存 `data\*.db` 与 `reports\`，不进仓）

改代码在仓里改，改完 `git push`，再跑一次同步（只覆盖仓内已跟踪文件，库和长图不动）：

```powershell
& 'E:\Github\本地薅羊毛MCP\tools\sync-to-deploy.ps1'
```

仓里 `.gitattributes` 是 `* -text`（不做 CRLF 转换），所以仓内文件与运行目录逐字节一致，改动不会被换行符差异污染。

## 能干什么（功能清单）

### 1. 多城市分库

一个城市一套库和一套种子，互不共享基线——跨城比较会让“新增”判定失真。

- 已建：银川、吴忠、中卫、固原、石嘴山、灵武、天津、沧州、献县（`deals.py cities` 可看现状）
- 城市名走拼音 slug：`data/deals-<slug>.db`、`seeds/deals_seed_<slug>_<日期>.json`
- 新城市首跑是**冷启动**：全部条目记为基线、不标“新增”，否则第二天整城都变“新增”

### 2. 三段排序（种子比对）

每天抓到的条目与同城种子比：`rank 0` **今日新增** → `rank 1` **价格/套餐有变动**（涨价单独标）→ `rank 2` 与种子一致。排序键 `(rank, price)`，所以新出现的便宜货永远在最上面。

### 3. 有效期判定

- `valid_to` 已过 → 过期，剔除，不进“今天能去”的清单
- `valid_from` 未到 → `pending`，单列“未生效”，不混进当日推荐
- **3 天内到期** → 单独置顶一块「快到期 · 3 天内结束」，按剩余天数升序；0 天写「今天到期」
- 没有截止信息的条目不猜日期，也不进快到期块

### 4. 负面剔除

`negative` 字段有具体事实（隐形收费、称重不足、卫生问题、服务缩水、券不能用）或评分 < 3.0 → `blocked`，不推荐、不进分享页，只在末尾列原因。评分 3.0–4.0 保留但必须在备注写清低分原因。只凭“感觉一般”不算负面。

### 5. 引流价置顶

到手价 ≤ 3 元或折扣 ≤ 2.5 折按“开业引流价”处理，分享页单独抽出第一段高亮，并按到手价升序。阈值可按城市覆盖（`store.BAIT_OVERRIDES`），小城物价不同，不套一个阈值。

### 6. 历史价格（判“真便宜”还是“原价虚高”）

每次 `ingest` / `seed` 见到有价条目就往 `price_history` 记一行，据此给两个结论：

| 结论 | 口径 |
| --- | --- |
| 近 30 天最低 | 当前价 ≤ 近 30 天最低价，**且至少攒了 3 条记录** |
| 较上周涨 / 降 X 元 | 与 7 天前最后一条记录比 |

记录不足 3 条一律不喊“最低”——只抓过一两次就喊历史最低属于骗人。标签出现在分享页、日报、命令行三处。

### 7. 在榜天数 / 新上榜（判“有没有新鲜货”）

每见到一次落一条 `presence(item_id, day)`，同一天重复跑只算一天：

- **新上榜**：库里第一次出现的日期就是今天
- **在榜 N 天**：出现过 N 次（N ≥ 2 才显示；是“出现过几次”，不是“连续在榜”）

老库升级按 `first_seen` / `last_seen` 回填，只回填这两个已知日期，不猜中间天数。

### 8. 达人视频转文案（达标才收）

`video_search` 找当日探店 → `extract_video` 取 ASR → `caption-gate` 过五道闸（正文 ≥ 120 字、含明确价格、含可定位门店、含有效期或购买渠道、不含负面事实）→ 达标的才入库。闸门写死在脚本里，改口径就改脚本，不靠口头放宽。

### 9. 手动加单

用户刷到好券丢个链接过来，也走同一套判定进库：

```bash
deals.py add --city 银川 --items one.json          # 单条或 items 数组
deals.py add --city 银川 --items one.json --gate   # 达人来源，先过文案闸门
```

走同一套有效期/负面/价格流水/在榜记录，**不建种子、不记 run**，不会污染“今日新增”的基准；同店同套餐按 id 覆盖更新。`note` 自动带「手动加单 · 达人 @账号 视频链接」，事后可追溯。

### 10. 交付：分享页 + 长图

- `share` 出手机端 HTML：标题带城市、每条带锚点和链接（没有团购直链时回落“抖音搜索直达”，不假装是商品页）、右上角只有深浅主题开关
- `shot` 用无头 Chromium 渲成整页 PNG，自动裁底部空白、顶部留 60px，**高度 > 5900px 自动等比压缩**（云端客户端单边 6000px 是硬限，超了会被当白图吞掉）
- `--compact N` 只渲前 N 条精选（引流价取最低 4 条 + 新增→变价→常驻填满），页面本身始终全量
- 页面**不加任何功能按钮**：手机 WebView 里剪贴板、跨域取图、长按保存都不可用，要图就出服务端长图

### 11. 全国基础单位（任意地名都能落地）

到县级的骨架索引：31 省 / 334 地 / 2851 县，另记 124 个开发区、管理区（标 `formal=0`，不当作城市）。存在 `data\regions.db`，由 `tools/build_regions.py` 从公开行政区划数据集生成，全部 6 位 adcode，省地县父子可回溯。

```bash
python tools/build_regions.py            # 生成 regions.db（CSV 缓存在 .regions_cache\）
deals.py geo --city 兴庆区                # adcode / 层级 / 父级 / 实际库名 / 是否已有库 / 条数
deals.py geo --city 徐州鼓楼区            # 同名区要写全，全国“鼓楼区”有 4 处
```

- 区县**默认并入所属地级市库**（兴庆区 → `deals-yinchuan.db`），不拆碎片库；直辖市的区并入整市（东城区 → `deals-beijing.db`、浦东新区 → `deals-shanghai.db`）；省直辖县级市（济源、仙桃、五指山、石河子）父级是虚拟节点，独立建库；功能区按自己的 adcode 单独一套
- 按这个口径，全国铺满 **374 套**（333 个实体地级 + 4 个直辖市 + 32 个省直辖县级单位 + 5 个历史县级库），不是 2851 套
- `deals.py targets` 查台账：总数/已建/待建、按省分布、每套的 adcode 与库名；`--status built|pending`、`--province 河北`、`--json`
- **不预建空库**：跑到哪个城市才建哪个库，空库只会把 `cities`、`export` 拖慢
- 真要按区县单独攒基线时加 `--carve`，库名用 adcode（`deals-640104.db`）
- 表**不进仓库**（`*.db` 全在 `.gitignore`），两端各自跑一遍构建或互拷；缺表时 `geo` 会提示，`city_slug()` 退回旧的 12 城硬编码，老库不受影响
- 校验：`tests\regions_check.py`（层级/adcode/父子）、`tests\city_resolve_check.py`（12 个老城库名必须一字不变）

### 12. 运维命令

- `prune --keep-days 3`：只清 `reports/` 里的图、页、日报（`shot` 成功后会自动跑一次）
- `export` / `import --mode replace|merge`：整库导出 JSON / 灌回（先自动备份 `.bak-时间戳`），用于两端数据对齐
- `status` / `cities` / `validate`：库概况、各城一览、重判有效期

## 目录

```
E:\Project\本地薅羊毛MCP\
├── server.py         MCP stdio 服务（JSON-RPC 2.0，五工具）
├── store.py          种子 / 差异排序 / 有效期 / 负面剔除 / 价格流水 / 在榜 / SQLite
├── daily.py          每日跑批 CLI
├── mcp.example.json  MCP 配置模板（真 mcp.json 由 tools/make_config.py 生成）
├── seed\             各城基线种子
├── data\             deals-<slug>.db（银川、吴忠等）、regions.db（全国基础单位索引）
├── reports\          每日 Markdown 日报（跑起来后生成）
├── tests\            selfcheck.py / price_history_check.py / presence_check.py / backfill_check.py / regions_check.py / city_resolve_check.py
├── requirements.txt  依赖锁（Pillow 13.0.0，两端一致）
├── tools\            make_config.py / sync-to-deploy.ps1 / sync-to-deploy.sh / build_regions.py / backfill_from_reports.py
└── skill\deals-wool\ 技能版（分享页 + 长图）
    ├── SKILL.md      技能说明（跑批口径、红线、命令）
    ├── scripts\      deals.py、store.py
    ├── data\         各城库（银川/吴忠/献县/灵武/天津）+ regions.db
    └── seeds\        种子
```

`data\` 下是 MCP 版自己的库，`skill\deals-wool\data\` 下是技能版的库，两边独立，别混用。两份 `store.py` 内容必须完全一致（仓库根的与技能版各一份）。

## 交付边界：只给代码，不给数据

这个仓是**给别人用的**，所以：

- 只提交源代码、文档、配置模板（`mcp.example.json`、`requirements.txt`）；**不带任何采集数据**——库里是真实门店、价格、地址，属于使用者自己产生的数据；
- `seed\`、`skill\deals-wool\seeds\` 里只有 `.gitkeep` 占位。第一次跑某城市直接 `ingest` 冷启动（记基线、`rank=2`、统计里给 `baseline`），想留基线就把当日 items 按 `seeds/deals_seed_<slug>_<日期>.json` 存好，次日 `init` 会读该城最新一个；
- `data\*.db`、`reports\`、`.venv\`、`mcp.json` 都在 `.gitignore` 里，别强行 `git add -f`；
- 我们自己的种子和库只留在各自的机器上，走本地/私有通道，不进这个仓。

## 环境：两端用同一套虚拟环境（关键）

`.venv` 不进仓，两端各建一份，但**依赖版本锁定在 `requirements.txt`（Pillow 13.0.0）**，所以出图、裁边、主题表现一致。系统 Python 版本允许不同（本机 3.13.9、云主机 3.12.11），MCP 版零第三方依赖，只有技能版长图用 Pillow。

```powershell
# Windows 本机
cd E:\Project\本地薅羊毛MCP
& 'D:\BuildTools\Python313\python.exe' -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```bash
# Linux 云主机
cd /home/user/Doubao/chats/38458421860230658/deals-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

之后一切命令都用 `.venv` 里的解释器：Windows `.venv\Scripts\python.exe`、Linux `.venv/bin/python`。不要用系统 `python`／`python3`，否则 Pillow 版本一变，同一份页面渲出的长图和宽度就可能不同。

本机另需浏览器出图：Chrome `D:\Program\Chrome\chrome.exe`（自动探测，`DEALS_CHROME` 可强制指定）、Playwright 版 Chromium、EdgeCore 任选其一。云端用 `chromium`。

## 常用命令

```powershell
$py = 'E:\Project\本地薅羊毛MCP\.venv\Scripts\python.exe'
cd E:\Project\本地薅羊毛MCP

# 三个自检（种子→比对→过期剔除 / 价格流水 / 在榜+到期+加单）
& $py tests\selfcheck.py
& $py tests\price_history_check.py
& $py tests\presence_check.py

# 当 MCP 服务跑
& $py server.py --city 银川
```

技能版（分享页 + 长图）：

```powershell
$py = 'E:\Project\本地薅羊毛MCP\.venv\Scripts\python.exe'
cd E:\Project\本地薅羊毛MCP\skill\deals-wool\scripts

& $py deals.py cities
& $py deals.py status  --city 银川
& $py deals.py ingest  --city 银川 --items D:\tmp\day.json
& $py deals.py add     --city 银川 --items D:\tmp\one.json
& $py deals.py share   --city 银川
& $py deals.py shot    --city 银川 --compact 12   # 输出到 ..\reports\share-<slug>-<日期>.png
& $py deals.py export  --city 银川 --out D:\tmp\dump.json
& $py deals.py import  --city 银川 --from D:\tmp\dump.json --mode replace
```

## 接进 MCP 客户端

`mcp.json` 不进仓（两端绝对路径不同），由脚本按本机生成：

```powershell
& 'E:\Project\本地薅羊毛MCP\.venv\Scripts\python.exe' tools\make_config.py --root E:\Project\本地薅羊毛MCP
```

```bash
/home/user/Doubao/chats/38458421860230658/deals-mcp/.venv/bin/python tools/make_config.py
```

生成的 `command` 就是本机 `.venv` 解释器，`args` 是本机 `server.py` 绝对路径 + `--city`。换城市用 `--city 吴忠`；`mcp.example.json` 是模板，仅作对照。

## 补数据（把历史日报回填成日明细）

`reports/` 里留着的历史日报（`deals-<slug>-YYYY-MM-DD.md`）能回填成最小粒度：那天哪条在榜、那条多少钱。

```powershell
& 'D:\BuildTools\Python313\python.exe' tools\backfill_from_reports.py --db skill\deals-wool\data\deals-yinchuan.db --city 银川 --reports skill\deals-wool\reports --write
```

```bash
.venv/bin/python tools/backfill_from_reports.py --db skill/deals-wool/data/deals-yinchuan.db --city 银川 --reports skill/deals-wool/reports --write
```

口径（别改）：

- 只写 `presence`（那天在榜）和 `price_history`（那天的价，`source='backfill'`）；不加 `--write` 是 dry-run，只打对账清单（天数、条数、孤儿、冲突）。
- 补录的价**不算正史**，不参与「近 30 天最低 / 较上周涨跌」——那两个只用真实跑批攒出来的行。
- 日报里出现过、库里已经没有的店（下架、改名）：按 `poi+product` 建一条 `status='archived'` 留档，不进今日推荐。
- 某天没跑批就是那天没数据，不猜、不平移；同日同条价格冲突时保留原有行，脚本在 `conflicts` 里报出来。
- 历史日报只有 `.md` 才能解析，只有 `.html` 的城市（如灵武、吴忠）补不了，别硬凑。
## 与云主机的关系

- **代码同源**：同一个 GitHub 仓。提交与推送只在电脑端做（云端没有推送凭据），云主机只 `git pull --ff-only` 跟随。
- **云主机已改软链**：`/runtime/user_skills/deals-wool` 指向云端仓的 `skill/deals-wool`，`pull` 完即生效，不用再拷文件；库、种子、`reports/` 实际就在仓目录里（被 gitignore，不进远端）。**别在云端仓目录跑 `git clean -xfd`**，会删掉本地的库和种子。
- **电脑端仍是实体副本**：改完要跑 `tools/sync-to-deploy.ps1` 覆盖 `E:\Project\本地薅羊毛MCP`。
- **数据各自独立**：`data\*.db` 与 `reports\` 不进仓（公开仓不能带“距你 xxx 米”这类定位备注）。要对齐数据就 `export` / `import`，别手改 db；`price_history` 与 `presence` 都在导出表里，不会因为换机器丢掉历史。
