#!/usr/bin/env python3
"""薅羊毛 MCP 服务器（stdio / JSON-RPC 2.0，无第三方依赖）。

启动：  python3 server.py --city 银川           # 按城市自动选 data/deals-<slug>.db
带数据：python3 server.py --db /path/to/deals.db  # 固定库（覆盖 --city）

暴露工具
  seed      写入种子基线
  ingest    当日数据入库：新增/变动排最前，过期剔除
  validate  重新校验全部条目有效期
  list      读取今日可薅清单
  report    输出 Markdown 日报
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import store  # noqa: E402

SERVER_INFO = {"name": "deals-wool-mcp", "version": "0.1.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "seed",
        "description": "把首次抓到的条目写成种子基线；后续 ingest 以它做差异比对。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 银川/吴忠；缺省用服务启动时的 --city"}, 
                "items": {"type": "array", "items": {"type": "object"},
                          "description": "条目数组；不传则加载 seed/ 目录下的种子文件"},
                "seed_file": {"type": "string", "description": "种子 JSON 路径"},
                "label": {"type": "string", "description": "备注名"},
            },
        },
    },
    {
        "name": "ingest",
        "description": "当日搜索结果入库：种子中没有的新条目、价格或套餐有变动的条目排在前面，未变动排后；过期剔除、未生效单列。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 银川/吴忠；缺省用服务启动时的 --city"}, 
                "items": {"type": "array", "items": {"type": "object"},
                          "description": "当日抓取的条目数组"},
                "ref_date": {"type": "string", "description": "判定基准日期 YYYY-MM-DD，默认今天"},
            },
            "required": ["items"],
        },
    },
    {
        "name": "validate",
        "description": "按 valid_from / valid_to / purchase_window_days 重新校验有效期，过期的标记剔除。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 银川/吴忠"},
                "ref_date": {"type": "string", "description": "判定基准日期 YYYY-MM-DD，默认今天"},
            },
        },
    },
    {
        "name": "list",
        "description": "读取当日可薅清单（只含有效条目），按新增→变动→未变动、再按价格升序。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 银川/吴忠"},
                "limit": {"type": "integer", "default": 50},
                "include_pending": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "report",
        "description": "输出 Markdown 日报，分「今日新增 / 有变动 / 与种子一致」，并列出未生效条目。",
        "inputSchema": {"type": "object", "properties": {"city": {"type": "string", "description": "城市名，如 银川/吴忠"}}},
    },
]


def _load_seed_file(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data["items"] if isinstance(data, dict) else data


BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CITY = store.DEFAULT_CITY


def db_for(city: str, fixed_db: str = "") -> str:
    """一个城市一套库；显式 --db 时以它为准。"""
    if fixed_db:
        return fixed_db
    return os.path.join(BASE, "data", f"deals-{store.city_slug(city)}.db")


def _auto_seed_file(city: str) -> str:
    base = os.path.join(BASE, "seed")
    prefix = f"deals_seed_{store.city_slug(city)}_"
    files = sorted(f for f in os.listdir(base) if f.startswith(prefix) and f.endswith(".json")) \
        if os.path.isdir(base) else []
    if not files:
        raise RuntimeError(f"seed/ 目录下没有 {city} 的种子（应为 {prefix}<日期>.json）")
    return os.path.join(base, files[-1])


def call_tool(name: str, args: dict, fixed_db: str = "", default_city: str = DEFAULT_CITY) -> dict:
    city = (args.get("city") or default_city).strip() or DEFAULT_CITY
    conn = store.connect(db_for(city, fixed_db))
    store.set_city(conn, city)
    try:
        if name == "seed":
            items = args.get("items")
            if not items:
                items = _load_seed_file(args.get("seed_file") or _auto_seed_file(city))
            return store.seed(conn, items, args.get("label", ""))
        if name == "ingest":
            ref = None
            if args.get("ref_date"):
                ref = datetime.strptime(args["ref_date"], "%Y-%m-%d").date()
            return store.ingest(conn, args["items"], ref)
        if name == "validate":
            ref = None
            if args.get("ref_date"):
                ref = datetime.strptime(args["ref_date"], "%Y-%m-%d").date()
            return store.validate_all(conn, ref)
        if name == "list":
            return store.list_active(conn, int(args.get("limit", 50)), bool(args.get("include_pending", False)))
        if name == "report":
            return {"markdown": store.report_markdown(conn)}
        raise ValueError(f"未知工具: {name}")
    finally:
        conn.close()


def respond(msg_id, result=None, error=None):
    body = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        body["error"] = error
    else:
        body["result"] = result
    sys.stdout.write(json.dumps(body, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg: dict, fixed_db: str = "", default_city: str = DEFAULT_CITY) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        respond(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        })
        return
    if method in ("notifications/initialized", "initialized"):
        return
    if method == "ping":
        respond(msg_id, {})
        return
    if method == "tools/list":
        respond(msg_id, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            payload = call_tool(name, args, fixed_db, default_city)
            text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
            respond(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
        except Exception as exc:  # 工具级错误回传，不中断服务
            respond(msg_id, {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True})
        return
    respond(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="", help="固定数据库路径；留空则按城市选库")
    ap.add_argument("--city", default=DEFAULT_CITY, help="默认城市")
    ns = ap.parse_args()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            respond(None, error={"code": -32700, "message": "Parse error"})
            continue
        handle(msg, ns.db, ns.city)


if __name__ == "__main__":
    main()
