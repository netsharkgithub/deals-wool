# 把仓库里已跟踪的文件同步到部署/运行目录（数据与长图不动）
param([string]$Target = 'E:\Project\本地薅羊毛MCP')
$ErrorActionPreference = 'Stop'
$src = Split-Path -Parent $PSScriptRoot
$tracked = & git -C $src ls-files
if ($LASTEXITCODE -ne 0) { throw "git ls-files 失败，源目录不是 git 仓库：$src" }
$n = 0
foreach ($f in $tracked) {
    $rel = $f -replace '/', '\'
    $from = Join-Path $src $rel
    $to = Join-Path $Target $rel
    $parent = Split-Path -Parent $to
    if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    Copy-Item -LiteralPath $from -Destination $to -Force
    $n++
}
"已同步 $n 个文件：$src -> $Target"