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
├── mcp.json          MCP 客户端配置（已改成 Windows 绝对路径）
├── seed\             各城基线种子
├── data\             deals-<slug>.db（银川、吴忠等）
├── reports\          每日 Markdown 日报（跑起来后生成）
├── tests\selfcheck.py
└── skill\deals-wool\ 技能版（分享页 + 长图）
    ├── SKILL.md
    ├── scripts\      deals.py、store.py
    ├── data\         各城库（银川/吴忠/献县/灵武/天津）
    └── seeds\        种子
```

`data\` 下是 MCP 版自己的库，`skill\deals-wool\data\` 下是技能版的库，两边独立，别混用。

## 跑起来要 Python 3.9+

```powershell
& 'D:\BuildTools\Python313\python.exe' --version   # 3.13（本机 py -3 的默认）
```

本机已装：Python 3.13（`D:\BuildTools\Python313\python.exe`）、Pillow 13、Chrome `D:\Program\Chrome\chrome.exe`、Playwright 版 Chromium、EdgeCore。MCP 版零第三方依赖。

技能版 `shot` 会自动找浏览器（`DEALS_CHROME` 环境变量可强制指定路径），裁底部空白靠 Pillow。

## 常用命令

```powershell
$py = 'D:\BuildTools\Python313\python.exe'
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
$py = 'D:\BuildTools\Python313\python.exe'
cd E:\Project\本地薅羊毛MCP\skill\deals-wool\scripts

& $py deals.py cities
& $py deals.py status --city 银川
& $py deals.py ingest --city 银川 --items D:\tmp\day.json
& $py deals.py share  --city 银川
& $py deals.py shot   --city 银川 --compact 16   # 输出到 ..\reports\share-<slug>-<日期>.png
```

## 接进 MCP 客户端

把 `mcp.json` 里的 `mcpServers` 段整段拷进客户端配置。`command` 用 `python` 而不是 `python3`（Windows 上通常只有 `python` 这个名字）；如果本机是 py 启动器，改成 `py` 也行。

## 与云主机的关系

云主机那套继续在跑每日 8 点的定时任务，本机这套是另一份独立副本：库各自演进，互不同步。要从云主机同步最新条目，把它的 `data\deals-<slug>.db` 覆盖过来即可。
