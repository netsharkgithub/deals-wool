# 本地薅羊毛MCP · 银川（及多城）薅羊毛

本地 Windows 版布局。与云主机上同一套代码，改为在本机跑：数据、脚本、库都落在 `E:\Project\本地薅羊毛MCP`。

## 两个位置

- 源码仓：`E:\Github\本地薅羊毛MCP`（git，远端 `https://github.com/netsharkgithub/deals-wool`，main）
- 运行目录：`E:\Project\本地薅羊毛MCP`（MCP 配置与定时任务指向这里，存 `data\*.db` 与 `reports\`，不进仓）

改代码在仓里改，改完 `git push`，再跑一次同步（只覆盖仓内已跟踪文件，库和长图不动）：

```powershell
& 'E:\Github\本地薅羊毛MCP\tools\sync-to-deploy.ps1'
```

仓里 `.gitattributes` 是 `* -text`（不做 CRLF 转换），所以仓内文件与运行目录逐字节一致，改动不会被换行符差异污染。

## 目录

```
E:\Project\本地薅羊毛MCP\
├── server.py         MCP stdio 服务（JSON-RPC 2.0，五工具）
├── store.py          种子 / 差异排序 / 有效期判定 / 负面剔除 / SQLite
├── daily.py          每日跑批 CLI
├── mcp.example.json  MCP 配置模板（真 mcp.json 由 tools/make_config.py 生成）
├── seed\             各城基线种子
├── data\             deals-<slug>.db（银川、吴忠等）
├── reports\          每日 Markdown 日报（跑起来后生成）
├── tests\selfcheck.py
├── requirements.txt  依赖锁（Pillow 13.0.0，两端一致）
├── tools\            make_config.py / sync-to-deploy.ps1 / sync-to-deploy.sh
└── skill\deals-wool\ 技能版（分享页 + 长图）
    ├── SKILL.md
    ├── scripts\      deals.py、store.py
    ├── data\         各城库（银川/吴忠/献县/灵武/天津）
    └── seeds\        种子
```

`data\` 下是 MCP 版自己的库，`skill\deals-wool\data\` 下是技能版的库，两边独立，别混用。

## 交付边界：只给代码，不给数据

这个仓是**给别人用的**，所以：

- 只提交源代码、文档、配置模板（`mcp.example.json`、`requirements.txt`）；**不带任何采集数据**——库里是真实门店、价格、地址，属于使用者自己产生的数据；
- `seed\`、`skill\deals-wool\seeds\` 里只有 `.gitkeep` 占位。第一次跑某城市直接 `ingest` 冷启动（记基线、`rank=2`、统计里给 `baseline`），想留基线就把当日 items 按 `seeds/deals_seed_<slug>_<日期>.json` 存好，次日 `init` 会读该城最新一个；
- `data\*.db`、`reports\`、`.venv\`、`mcp.json` 都在 `.gitignore` 里，别强行 `git add -f`；
- 我们自己的种子和库只留在各自的机器上，走本地/私有通道，不进这个仓。

## 环境：两端用同一套虚拟环境（关键）

`.venv` 不进仓，两端各建一份，但**依赖版本锁定在 `requirements.txt`（Pillow 13.0.0）**，所以出图、裁边、主题表现一致。系统 Python 版本允许不同（本机 3.13.9、云主机 3.12.11），MCP 版零第三方依赖，只有技能版长图用 Pillow。

建环境（各端各跑一次）：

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

技能版 `shot` 会自动找浏览器（`DEALS_CHROME` 环境变量可强制指定路径），裁底部空白靠 Pillow。

## 常用命令

```powershell
$py = 'E:\Project\本地薅羊毛MCP\.venv\Scripts\python.exe'
cd E:\Project\本地薅羊毛MCP

# 自检（种子 → 当日比对 → 过期剔除 + MCP 握手）
& $py tests\selfcheck.py

# 当 MCP 服务跑
& $py server.py --city 银川

# 每日跑批
& $py daily.py --init
& $py daily.py --items seed\deals_seed_yinchuan_2026-12-05.json --date 2026-12-05
```

技能版（分享页 + 长图）：

```powershell
$py = 'E:\Project\本地薅羊毛MCP\.venv\Scripts\python.exe'
cd E:\Project\本地薅羊毛MCP\skill\deals-wool\scripts

& $py deals.py cities
& $py deals.py status --city 银川
& $py deals.py ingest --city 银川 --items D:\tmp\day.json
& $py deals.py share  --city 银川
& $py deals.py shot   --city 银川 --compact 16   # 输出到 ..\reports\share-<slug>-<日期>.png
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

## 与云主机的关系

云主机那套继续跑每日 8 点的定时任务。两端**代码同源**（同一个 GitHub 仓），**数据各自独立**（`data\*.db` 与 `reports\` 不进仓，公开仓不能带"距你 xxx 米"这类定位备注）。

代码改动方向：任一端改完 `git push`，另一端 `git pull` 后跑一次 `tools/sync-to-deploy`（Windows `.ps1`／Linux `.sh`）刷新运行目录。库要合并是另一件事，得按 id 取并集，暂未做。
