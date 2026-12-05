#!/usr/bin/env python3
"""按当前操作系统生成本机的 MCP 客户端配置（mcp.json）。

为什么要有它：两端（Windows 本机 / Linux 云主机）的绝对路径天然不同，
mcp.json 因此不进仓库；仓库只放 mcp.example.json 模板，各端自己生成。

用法：
    .venv/Scripts/python.exe tools/make_config.py            # Windows
    .venv/bin/python         tools/make_config.py --city 吴忠 # Linux

生成内容 = 项目根 .venv 里的解释器 + 项目根 server.py 的绝对路径。
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def venv_python(root: Path) -> Path:
    if os.name == "nt":
        return root / ".venv" / "Scripts" / "python.exe"
    return root / ".venv" / "bin" / "python"


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 mcp.json（本机绝对路径）")
    ap.add_argument("--city", default="银川", help="默认城市，写进 args")
    ap.add_argument("--root", default=None,
                    help="部署根目录（含 server.py 与 .venv），默认取本脚本所在仓库根")
    ap.add_argument("--out", default=None, help="输出路径，默认 <root>/mcp.json")
    ns = ap.parse_args()

    root = Path(ns.root).resolve() if ns.root else ROOT
    py = venv_python(root)
    if py.exists():
        command = py
    else:
        print(f"[警告] 未找到虚拟环境解释器 {py}，暂用当前解释器 {sys.executable}；"
              f"先按 requirements.txt 建好 .venv 再重跑本脚本", file=sys.stderr)
        command = Path(sys.executable)

    server = root / "server.py"
    cfg = {
        "mcpServers": {
            "deals-wool": {
                "command": str(command),
                "args": [str(server), "--city", ns.city],
            }
        }
    }

    out = Path(ns.out) if ns.out else root / "mcp.json"
    out.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {out}")
    print(f"  command = {command}")
    print(f"  args    = {server} --city {ns.city}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
