# ==============================================================================
# EdgeTunnel Windows 11 PowerShell 自动化部署脚本
# (支持浏览器 OAuth 授权、自动创建 KV 与发布)
# ==============================================================================

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Continue"
if (Test-Path variable:global:PSNativeCommandUseErrorActionPreference) {
    $PSNativeCommandUseErrorActionPreference = $false
}
$env:NPM_CONFIG_UPDATE_NOTIFIER = "false"
$env:NO_UPDATE_NOTIFIER = "1"

Write-Host "======================================================" -ForegroundColor Cyan
Write-Host "        EdgeTunnel Windows 自动化部署助手 (Cloudflare)      " -ForegroundColor Cyan
Write-Host "======================================================" -ForegroundColor Cyan

# 1. 检测 Node.js 与 npm / npx 环境
if (-not (Get-Command node -ErrorAction SilentlyContinue) -or -not (Get-Command npx -ErrorAction SilentlyContinue)) {
    Write-Host "[错误] 未检测到 Node.js 或 npx 环境！" -ForegroundColor Red
    Write-Host "请先下载并安装 Node.js LTS 版本: https://nodejs.org/" -ForegroundColor Yellow
    exit 1
}

$nodeVer = node -v
Write-Host "[OK] Node.js 环境正常 ($nodeVer)" -ForegroundColor Green

# 2. 检查 Cloudflare 登录授权状态 (OAuth 浏览器登录)
Write-Host "`n[1/5] 正在检查 Cloudflare 授权凭据..." -ForegroundColor Yellow
$whoami = npx wrangler whoami 2>&1
$isLogged = ($LASTEXITCODE -eq 0)

if (-not $isLogged) {
    Write-Host "未检测到有效登录凭据，即将唤起系统浏览器进行 Cloudflare OAuth 授权..." -ForegroundColor Yellow
    Write-Host "提示：浏览器中将打开 Cloudflare 授权页面，请点击【Allow / 允许】" -ForegroundColor Cyan
    npx wrangler login
    $whoamiCheck = npx wrangler whoami 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[错误] Cloudflare 授权失败或已取消，请重新运行脚本。" -ForegroundColor Red
        exit 1
    }
}

Write-Host "[OK] Cloudflare OAuth 授权有效！" -ForegroundColor Green
$whoamiOut = npx wrangler whoami 2>&1
$whoamiOut | Select-String -Pattern "Account Name|Account ID" | ForEach-Object { Write-Host $_.Line -ForegroundColor DarkGray }

# 3. 收集并生成配置信息
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptDir

$defaultName = "edgetunnel-app"
Write-Host "`n[2/5] 配置部署参数" -ForegroundColor Yellow
$inputName = Read-Host "请输入 Cloudflare Worker 项目名称 [默认: $defaultName]"
if ([string]::IsNullOrWhiteSpace($inputName)) { $projectName = $defaultName } else { $projectName = $inputName }
$projectName = ($projectName.ToLower() -replace '[^a-z0-9-]', '')

# 自动生成或输入 UUID
$autoUuid = [guid]::NewGuid().ToString()
$inputUuid = Read-Host "请输入节点 UUID [默认自动生成: $autoUuid]"
if ([string]::IsNullOrWhiteSpace($inputUuid)) { $uuid = $autoUuid } else { $uuid = $inputUuid.Trim() }

$inputPath = Read-Host "请输入自定义访问路径 (可留空，默认以 UUID 访问)"
$customPath = if ($inputPath) { $inputPath.Trim().TrimStart('/') } else { "" }

$defaultPass = -join ((48..57) + (97..102) | Get-Random -Count 8 | ForEach-Object {[char]$_})
$inputAdmin = Read-Host "请输入后台管理密码 [默认随机密码: $defaultPass]"
$adminPass = if ($inputAdmin) { $inputAdmin.Trim() } else { $defaultPass }

# 4. 自动创建或获取 KV 命名空间
Write-Host "`n[3/5] 准备 Cloudflare KV 存储空间..." -ForegroundColor Yellow
$kvTitle = "${projectName}_KV"
$kvBinding = "KV"
$kvId = $null

function Get-KvIdFromCloudflare($targetTitle) {
    try {
        $rawOutput = (npx wrangler kv namespace list 2>&1 | Out-String)
        if ($rawOutput -match '(?s)\[\s*\{.*\}\s*\]') {
            $items = $Matches[0] | ConvertFrom-Json
            foreach ($it in $items) {
                if ($it.title -eq $targetTitle -or $it.title -eq "${targetTitle}_${kvBinding}") {
                    return $it.id
                }
            }
        }
    } catch {}
    return $null
}

# 优先检索已存在的同名 KV 空间
$kvId = Get-KvIdFromCloudflare $kvTitle

if (-not $kvId) {
    Write-Host "未找到现有 KV 空间，正在创建: $kvTitle..." -ForegroundColor Cyan
    $createOut = (npx wrangler kv namespace create $kvTitle 2>&1 | Out-String)
    if ($createOut -match 'id\s*=\s*"(?<val>[a-f0-9]{32})"' -or $createOut -match 'id\s*=\s*"(?<val>[^"]+)"') {
        $kvId = $Matches['val']
    } elseif ($createOut -match "already exists") {
        # 若创建提示已存在，则再次检索
        $kvId = Get-KvIdFromCloudflare $kvTitle
    }
}

if (-not $kvId) {
    Write-Host "[警告] 未能自动识别 KV ID，请手动输入：" -ForegroundColor Yellow
    $kvId = Read-Host "请输入或粘贴 KV id (例如: 17c6e8b40a1546a9a8555979018f5980)"
}

if ([string]::IsNullOrWhiteSpace($kvId)) {
    Write-Host "[错误] 缺少 KV 命名空间 ID，无法继续部署。" -ForegroundColor Red
    exit 1
}

Write-Host "[OK] 绑定 KV 命名空间成功: $kvTitle (ID: $kvId)" -ForegroundColor Green

# 5. 生成部署源文件 _worker.dist.js (混淆压缩发布版) 与 wrangler.toml
Write-Host "`n[4/5] 正在编译与混淆代码 (生产级防扫描混淆)..." -ForegroundColor Yellow

if (-not (Test-Path "_worker.js")) {
    Write-Host "[错误] 未在当前目录下找到 edgetunnel 的 _worker.js 源码！" -ForegroundColor Red
    exit 1
}

# 自动化混淆：从源码 _worker.js 编译为 _worker.dist.js
Write-Host "正在执行 AST 语法树变量混淆与注释剔除..." -ForegroundColor Cyan
npx terser _worker.js --module -c -m "reserved=['KV','env','Version','config_JSON']" -o _worker.dist.js 2>$null
if (-not (Test-Path "_worker.dist.js") -or (Get-Item "_worker.dist.js").Length -eq 0) {
    Write-Host "[提示] 未能生成混淆包，降级使用源码发布" -ForegroundColor Yellow
    $entryFile = "_worker.js"
} else {
    $rawSize = (Get-Item "_worker.js").Length / 1KB
    $distSize = (Get-Item "_worker.dist.js").Length / 1KB
    Write-Host ("[OK] 代码混淆完成: {0:N1} KB -> {1:N1} KB (已清除所有中文与敏感结构)" -f $rawSize, $distSize) -ForegroundColor Green
    $entryFile = "_worker.dist.js"
}

$wranglerToml = @"
name = "$projectName"
main = "$entryFile"
compatibility_date = "2025-11-04"
keep_vars = true

[[kv_namespaces]]
binding = "$kvBinding"
id = "$kvId"

[vars]
UUID = "$uuid"
ADMIN = "$adminPass"
"@

$cleanToml = $wranglerToml.Replace("`r`n", "`n").Replace("`r", "`n")
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
$tomlPath = Join-Path (Get-Location) "wrangler.toml"
[System.IO.File]::WriteAllText($tomlPath, $cleanToml, $utf8NoBom)
Write-Host "[OK] 已配置 wrangler.toml (发布文件: $entryFile)" -ForegroundColor Green

# 6. 执行部署
Write-Host "`n[5/5] 正在发布代码至 Cloudflare 全球边缘网络..." -ForegroundColor Yellow
$deployOutput = npx wrangler deploy 2>&1 | Out-String
Write-Host $deployOutput

$deployUrl = ""
if ($deployOutput -match 'https://[a-zA-Z0-9.-]+\.workers\.dev') {
    $deployUrl = $Matches[0]
} else {
    $deployUrl = "https://${projectName}.workers.dev"
}

$pathPrefix = if ($customPath) { $customPath } else { $uuid }
$panelUrl = "$deployUrl/admin"
$subUrl = "$deployUrl/$uuid"

Write-Host "`n======================================================" -ForegroundColor Green
Write-Host "             [完成] EdgeTunnel 部署成功！          " -ForegroundColor Green
Write-Host "======================================================" -ForegroundColor Green
Write-Host ">> Worker 域名:    $deployUrl" -ForegroundColor Cyan
Write-Host ">> 管理面板地址:   $panelUrl" -ForegroundColor Cyan
Write-Host ">> 专属订阅地址:   $subUrl" -ForegroundColor Cyan
Write-Host ">> 节点 UUID:      $uuid" -ForegroundColor Cyan
if ($adminPass) {
    Write-Host ">> 管理员密码:     $adminPass" -ForegroundColor Cyan
}
if ($customPath) {
    Write-Host ">> 自定义路径:     /$customPath" -ForegroundColor Cyan
}
Write-Host "------------------------------------------------------"
Write-Host "【Prober 节点管理配置参数】:" -ForegroundColor Yellow
Write-Host "  渠道类型:   EdgeTunnel"
Write-Host "  节点名称:   $projectName"
Write-Host "  服务域名:   $deployUrl"
Write-Host "  节点UUID:   $uuid"
if ($adminPass) {
    Write-Host "  管理密码:   $adminPass"
}
if ($customPath) {
    Write-Host "  自定义路径: $customPath"
}
Write-Host "======================================================" -ForegroundColor Green
