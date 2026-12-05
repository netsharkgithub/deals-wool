#!/usr/bin/env bash
# 把仓里已跟踪的文件同步到运行目录（库、reports 不动）。Linux/云端用。
# 用法：bash tools/sync-to-deploy.sh [目标目录]
set -euo pipefail
src="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
target="${1:-/home/user/Doubao/chats/38458421860230658/deals-mcp}"

if [ ! -d "$src/.git" ] && [ ! -f "$src/.git" ]; then
  echo "源目录不是 git 仓库：$src" >&2
  exit 1
fi

n=0
while IFS= read -r f; do
  mkdir -p "$target/$(dirname "$f")"
  cp -f "$src/$f" "$target/$f"
  n=$((n+1))
done < <(git -C "$src" ls-files)

echo "已同步 $n 个文件：$src -> $target"
