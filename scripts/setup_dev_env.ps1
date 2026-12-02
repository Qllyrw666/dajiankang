# 开发环境准备（仅 IDE / 类型检查需要；不影响运行与测试）
#
# 背景：项目依赖装在全局 Python 3.12，而 pyright/basedpyright 不读取
# 「--system-site-packages」继承来的全局包，导致 IDE 把 pytest/redis/neo4j
# 等全部报成「无法解析导入」。本脚本做两件事：
#   1) 建 .venv（继承全局 3.12 依赖，不重复安装）；
#   2) 建 .python-deps 目录联接指向全局 site-packages，供 pyrightconfig.json
#      的 extraPaths 以相对路径引用（不把绝对路径写进配置文件）。
#
# 两个产物都在 .gitignore 中，属于本机环境，不入库。

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = "py"
$ver = "-3.12"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[setup] 创建 .venv（--system-site-packages，继承全局依赖）..."
    & $py $ver -m venv --system-site-packages .venv
} else {
    Write-Host "[setup] .venv 已存在，跳过"
}

$sitePackages = (& $py $ver -c "import site; print(site.getsitepackages()[0])").Trim()
if (-not (Test-Path $sitePackages)) {
    throw "未找到全局 site-packages：$sitePackages"
}

if (-not (Test-Path ".python-deps")) {
    Write-Host "[setup] 创建 .python-deps -> $sitePackages"
    New-Item -ItemType Junction -Path ".python-deps" -Target $sitePackages | Out-Null
} else {
    Write-Host "[setup] .python-deps 已存在，跳过"
}

$pyright = ".venv\Scripts\basedpyright.exe"
if (Test-Path $pyright) {
    Write-Host "[setup] 运行类型检查..."
    & $pyright
} else {
    Write-Host "[setup] 未安装 basedpyright（可选：.venv\Scripts\python.exe -m pip install basedpyright）"
}

Write-Host "[setup] 完成：py -3.12 运行项目 / .venv 供 IDE 类型检查"
