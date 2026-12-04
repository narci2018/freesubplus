#Requires -Version 5.1
<#
.SYNOPSIS
    VPN Gate Client 一键打包脚本 (Windows 11 / PowerShell 5.1+)

.DESCRIPTION
    产物 (与 vpngate_client/build_installer.py 完全一致):
      dist\AuraNarcissus.exe                  绿色版单文件, 免安装双击即用
      dist\installer\AuraNarcissus_Setup.exe   Inno Setup 安装程序 (可选)

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\build.ps1              # 完整: EXE + 安装程序
    powershell -ExecutionPolicy Bypass -File .\build.ps1 -ExeOnly     # 仅绿色版 EXE
    powershell -ExecutionPolicy Bypass -File .\build.ps1 -InstallInno # 缺 Inno Setup 时自动 winget 安装
#>
param(
    [switch]$ExeOnly,        # 仅生成绿色版 EXE, 跳过安装程序
    [switch]$SkipInstaller,  # 同 -ExeOnly
    [switch]$NoClean,        # 不清理旧构建产物
    [switch]$SkipOpenVpn,    # 不嵌入 OpenVPN MSI (仅高级用户)
    [switch]$InstallInno,    # 未检测到 Inno Setup 时尝试用 winget 自动安装
    [switch]$Open,           # 构建完成后打开 dist 目录
    [string]$Version = "2.0.0"
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Dist = Join-Path $Root "dist"
$Build = Join-Path $Root "build"
$InstallerDir = Join-Path $Dist "installer"
$ExeName = "AuraNarcissus"

# ---------- 控制台 UTF-8 (防中文/emoji 乱码) ----------
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $null = & chcp.com 65001 2>$null
} catch { }

function Write-Step($n, $msg) { Write-Host "`n[$n] $msg" -ForegroundColor Cyan }
function Write-Ok($msg)       { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Warn2($msg)    { Write-Host "  [!] $msg" -ForegroundColor Yellow }
function Write-Die($msg)      { Write-Host "  [X] $msg" -ForegroundColor Red; exit 1 }

# 安全执行外部命令: 局部降级 EAP, 吞掉 NativeCommandError
# (PS5.1 下 EAP=Stop + stderr 重定向会把原生进程的 stderr 输出当成终止错误,
#  例如 PyInstaller 往 stderr 写 INFO 日志就会直接杀死构建脚本)
function Invoke-Native {
    param([string]$FilePath, [string[]]$ArgumentList)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $FilePath @ArgumentList 2>&1
        $code = $LASTEXITCODE
    } catch {
        $out = @($_.Exception.Message)
        $code = -1
    } finally {
        $ErrorActionPreference = $prev
    }
    return @{ ExitCode = $code; Output = $out }
}

Write-Host ("=" * 62) -ForegroundColor DarkGray
Write-Host "  VPN Gate Client 一键构建 (PowerShell)" -ForegroundColor White
Write-Host ("=" * 62) -ForegroundColor DarkGray

# ---------- 定位 Python ----------
function Get-PythonExe {
    foreach ($c in @(@{ exe = "py";     args = @("-3") },
                     @{ exe = "python"; args = @() })) {
        if (-not (Get-Command $c.exe -ErrorAction SilentlyContinue)) { continue }
        $r = Invoke-Native $c.exe ($c.args + @("-c", "import sys; print(sys.executable)"))
        if ($r.ExitCode -eq 0 -and $r.Output) {
            $line = ($r.Output | Select-Object -Last 1).ToString().Trim()
            if ($line -and (Test-Path $line)) { return $line }
        }
    }
    return $null
}

function Get-ISCC {
    $bases = @()
    if (${env:ProgramFiles(x86)}) { $bases += (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6") }
    if ($env:ProgramFiles)        { $bases += (Join-Path $env:ProgramFiles "Inno Setup 6") }
    $bases += (Join-Path $Root "tools\InnoSetup")
    foreach ($b in $bases) {
        $p = Join-Path $b "ISCC.exe"
        if (Test-Path $p) { return $p }
    }
    return $null
}

Write-Step "1/5" "检查运行环境..."
$python = Get-PythonExe
if (-not $python) { Write-Die "未找到 Python (需要 py 启动器或 python 在 PATH 中)" }
$pyVer = (& $python -c "import sys; print('%d.%d.%d' % sys.version_info[:3])")
Write-Ok "Python: $python ($pyVer)"

# 注意: python -c 成功时无输出, 只能以退出码判断, 不能用 -not $output
$r = Invoke-Native $python @("-c", "import PyInstaller")
if ($r.ExitCode -ne 0) {
    Write-Warn2 "缺少 pyinstaller, 正在自动安装..."
    & $python -m pip install -U pyinstaller 2>&1 | ForEach-Object { Write-Host "  $_" }
    if ($LASTEXITCODE -ne 0) { Write-Die "pyinstaller 安装失败" }
}
Write-Ok "PyInstaller 就绪"

# ---------- 清理 ----------
Push-Location $Root
try {
    if (-not $NoClean) {
        Write-Step "2/5" "清理旧构建产物..."
        # 先清掉残留进程, 避免旧 EXE 占用 dist 目录导致删除失败
        Get-Process $ExeName -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        foreach ($p in @($Build, $Dist, (Join-Path $Root "$ExeName.spec"))) {
            if (Test-Path $p -PathType Container) { Remove-Item $p -Recurse -Force }
            elseif (Test-Path $p -PathType Leaf)  { Remove-Item $p -Force }
        }
        Write-Ok "已清理 build\ dist\ 旧 spec"
    } else {
        Write-Step "2/5" "跳过清理 (-NoClean)"
    }

    # ---------- 收集 Anaconda Tcl/Tk/ffi DLL ----------
    # Anaconda 布局下 PyInstaller 常漏收这些 DLL (报 "DLL load failed while
    # importing _tkinter/_ctypes"), 与 build_installer.py 的 _collect_tcl_tk 一致。
    $basePrefix = (& $python -c "import sys; print(sys.base_prefix)").Trim()
    $dllDir = Join-Path $basePrefix "Library\bin"
    $libDir = Join-Path $basePrefix "Library\lib"
    $extraArgs = @()
    foreach ($dll in @("tcl86t.dll", "tk86t.dll", "zlib.dll", "ffi.dll", "ffi-7.dll", "ffi-8.dll")) {
        $p = Join-Path $dllDir $dll
        if (Test-Path $p) { $extraArgs += @("--add-binary", "$p;.") }
    }
    foreach ($lib in @("tcl8.6", "tk8.6", "tcl8")) {
        $p = Join-Path $libDir $lib
        if (Test-Path $p -PathType Container) {
            # 注意: 不能写成 @("--add-data", "a" + b) —— + 会作用于整个数组字面量
            $dest = "tcl_" + $lib.Replace(".", "_")
            $extraArgs += @("--add-data", "${p};${dest}")
        }
    }

    # ---------- 内置 xray 内核及数据文件 (中转订阅自动选线的本地代理核心) ----------
    $xrayExe = Join-Path $Root "tools\bundle\xray\xray.exe"
    $xrayDir = Join-Path $Root "tools\bundle\xray"
    if (Test-Path $xrayExe) {
        $extraArgs += @("--add-binary", "${xrayExe};resources/xray")
        foreach ($f in @("geoip.dat", "geosite.dat", "wintun.dll")) {
            $fp = Join-Path $xrayDir $f
            if (Test-Path $fp) { $extraArgs += @("--add-data", "${fp};resources/xray") }
        }
        Write-Ok "内置 xray 内核及辅助数据文件: $xrayExe"
    } else {
        Write-Warn2 "未找到 $xrayExe, 打包后的 EXE 中转功能将不可用!"
        Write-Warn2 "  请先运行一次源码模式 (自动下载), 或手动放置 xray.exe"
    }

    # ---------- PyInstaller 打包 ----------
    Write-Step "3/5" "PyInstaller 打包单文件 EXE..."
    $pyiArgs = @(
        "-m", "PyInstaller",
        "--onefile", "--noconsole",
        "--uac-admin",
        "--name", $ExeName,
        "--hidden-import", "tkinter",
        "--hidden-import", "socks",
        "--collect-all", "vpngate_client",
        "--collect-all", "customtkinter",
        "--collect-all", "darkdetect"
    ) + $extraArgs + @("run_app.py")

    $r = Invoke-Native $python $pyiArgs
    $r.Output | ForEach-Object { Write-Host "  $_" }
    if ($r.ExitCode -ne 0) { Write-Die "PyInstaller 打包失败" }

    $exePath = Join-Path $Dist "$ExeName.exe"
    if (-not (Test-Path $exePath)) { Write-Die "打包失败: 未找到 $exePath" }
    Write-Ok ("生成 {0} ({1:N1} MB)" -f $exePath, ((Get-Item $exePath).Length / 1MB))

    # ---------- 获取 OpenVPN MSI (嵌入安装程序, 目标机免手动安装) ----------
    $openVpnFile = $null
    $ovpnFilesLine = ""
    $ovpnCodeSection = ""
    if ($ExeOnly -or $SkipOpenVpn) {
        Write-Step "3.5/5" "跳过 OpenVPN 嵌入 (-ExeOnly / -SkipOpenVpn)"
    } else {
        Write-Step "3.5/5" "获取 OpenVPN 离线安装包 (嵌入安装程序)..."
        $ovpnVer = "2.6.14"
        $msiName = "OpenVPN-$ovpnVer-I001-amd64.msi"
        $bundled = Join-Path $Root "tools\bundle\$msiName"
        # curl -o 不会创建父目录, 必须先建好
        New-Item -ItemType Directory -Force -Path (Split-Path $bundled) | Out-Null
        if (Test-Path $bundled) {
            $openVpnFile = $bundled
            Write-Ok "使用本地已有: $bundled"
        } else {
            # 需要走代理的场景: 构建机常见网络受限, 支持 OVPN_PROXY 环境变量
            $proxies = @()
            if ($env:OVPN_PROXY) { $proxies += $env:OVPN_PROXY }
            $proxies += $null  # $null = 直连
            foreach ($px in $proxies) {
                $curlArgs = @("-sL", "-m", "600", "-o", $bundled,
                              "https://swupdate.openvpn.org/community/releases/$msiName")
                if ($px) { $curlArgs = @("--proxy", $px) + $curlArgs }
                $pxDesc = if ($px) { "经代理 $px" } else { "直连" }
                Write-Warn2 "下载 $msiName ($pxDesc)..."
                $r = Invoke-Native "curl.exe" $curlArgs
                $r.Output | ForEach-Object { Write-Host "  $_" }
                if ($r.ExitCode -eq 0 -and (Test-Path $bundled) -and (Get-Item $bundled).Length -gt 1MB) {
                    $openVpnFile = $bundled
                    Write-Ok ("已下载 {0} ({1:N1} MB)" -f $bundled, ((Get-Item $bundled).Length / 1MB))
                    break
                }
                if (Test-Path $bundled) { Remove-Item $bundled -Force -ErrorAction SilentlyContinue }
            }
        }
        if (-not $openVpnFile) {
            Write-Warn2 "OpenVPN MSI 获取失败, 安装程序将不含 OpenVPN (目标机需自备)。"
            Write-Warn2 "  · 可手动下载放入 tools\\bundle\\$msiName 后重跑"
            Write-Warn2 "  · 或设置环境变量 OVPN_PROXY=socks5h://127.0.0.1:10808 后重跑"
        } else {
            $ovpnFilesLine = "Source: `"$openVpnFile`"; DestDir: `"{tmp}`"; Flags: ignoreversion deleteafterinstall"
            # [Code] 段必须位于 .iss 末尾; 装完主程序后静默安装捆绑的 MSI (已装过则自动跳过/升级)
            $ovpnCodeSection = @'

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
begin
  if CurStep = ssPostInstall then
    Exec('msiexec.exe',
         '/i "' + ExpandConstant('{tmp}\OVPN_MSI_NAME_PLACEHOLDER') + '" ADDLOCAL=ALL /qn /norestart',
         '', SW_SHOW, ewWaitUntilTerminated, ResultCode);
end;
'@
            $ovpnCodeSection = $ovpnCodeSection.Replace('OVPN_MSI_NAME_PLACEHOLDER', $msiName)
        }
    }

    # ---------- Inno Setup 安装程序 ----------
    if ($ExeOnly -or $SkipInstaller) {
        Write-Step "4/5" "跳过安装程序 (-ExeOnly / -SkipInstaller)"
    } else {
        Write-Step "4/5" "生成 Inno Setup 安装程序..."

        $iscc = Get-ISCC
        if (-not $iscc -and $InstallInno) {
            if (Get-Command winget -ErrorAction SilentlyContinue) {
                Write-Warn2 "尝试通过 winget 安装 Inno Setup 6..."
                & winget install --id JRSoftware.InnoSetup -e --accept-source-agreements --accept-package-agreements
                $iscc = Get-ISCC
            } else {
                Write-Warn2 "本机无 winget, 请手动安装: https://jrsoftware.org/isdl.php"
            }
        }

        if (-not $iscc) {
            Write-Warn2 "未检测到 Inno Setup 6 (ISCC.exe), 已跳过安装程序生成。"
            Write-Warn2 "  · 安装后重跑: https://jrsoftware.org/isdl.php"
            Write-Warn2 "  · 或把 ISCC.exe 放到 tools\InnoSetup\ 目录"
        } else {
            $readme = Join-Path $Root "README.md"
            $readmeLine = if (Test-Path $readme) { $readme } else { "README.md" }

            # 安装向导语言: 官方版 Inno 不含中文, 依次尝试 本地已有 -> 自动下载 -> 回退英文
            $langIsl = @(
                (Join-Path $Root "tools\InnoSetup\Languages\ChineseSimplified.isl"),
                (Join-Path (Split-Path $iscc) "Languages\ChineseSimplified.isl")
            ) | Where-Object { Test-Path $_ } | Select-Object -First 1
            if (-not $langIsl) {
                $dlTo = Join-Path $Root "tools\InnoSetup\Languages\ChineseSimplified.isl"
                try {
                    Write-Warn2 "正在下载中文安装向导语言文件..."
                    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072
                    New-Item -ItemType Directory -Force -Path (Split-Path $dlTo) | Out-Null
                    # 官方 issrc 仓库已移除中文, 使用社区维护的 Inno 6.5+ 简体中文翻译;
                    # 首选 jsDelivr CDN (国内可达), GitHub Raw 备选
                    $urls = @(
                        "https://cdn.jsdelivr.net/gh/kira-96/Inno-Setup-Chinese-Simplified-Translation@main/ChineseSimplified.isl",
                        "https://raw.githubusercontent.com/kira-96/Inno-Setup-Chinese-Simplified-Translation/main/ChineseSimplified.isl"
                    )
                    foreach ($u in $urls) {
                        try {
                            Invoke-WebRequest -Uri $u -OutFile $dlTo -UseBasicParsing -TimeoutSec 30
                            if ((Get-Item $dlTo).Length -gt 1KB) { $langIsl = $dlTo; Write-Ok "已下载到 $dlTo"; break }
                        } catch { Write-Warn2 "源不可达: $u" }
                    }
                } catch {
                    Write-Warn2 "下载失败, 安装向导将回退为英文"
                }
            }
            $langLine = if ($langIsl) { 'Name: "chinesesimplified"; MessagesFile: "' + $langIsl + '"' }
                        else           { 'Name: "english"; MessagesFile: "compiler:Default.isl"' }

            # 单引号 here-string: 内容原样输出。
            # 注意: Inno Setup 常量是单花括号 {app}/{autopf}; 双花括号 {{app}} 是
            # 字面文本 (那是 Python .format 的转义写法), 用错会导致安装目录损坏。
            $iss = @'
; VPNGateClient Inno Setup Script (auto-generated by build.ps1)
[Setup]
AppName=VPN Gate Residential Client
AppVersion={VERSION}
AppPublisher=freesubplus
DefaultDirName={autopf}\AuraNarcissus
DefaultGroupName=AuraNarcissus
UninstallDisplayIcon={app}\AuraNarcissus.exe
OutputDir=installer
OutputBaseFilename=AuraNarcissus_Setup
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UseSetupLdr=x64
PrivilegesRequired=admin
WizardStyle=modern

[Languages]
{LANG_LINE}

[Files]
Source: "{EXE_PATH}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{README_PATH}"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "{XRAY_DIR}\*"; DestDir: "{app}\xray"; Flags: ignoreversion recursesubdirs createallsubdirs
{OVPN_FILES}

[Icons]
Name: "{group}\AuraNarcissus"; Filename: "{app}\AuraNarcissus.exe"; WorkingDir: "{app}"
Name: "{group}\卸载 AuraNarcissus"; Filename: "{uninstallexe}"
Name: "{autodesktop}\AuraNarcissus"; Filename: "{app}\AuraNarcissus.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"

[Run]
Filename: "{app}\AuraNarcissus.exe"; Description: "立即运行 AuraNarcissus"; Flags: nowait postinstall skipifsilent shellexec

[UninstallDelete]
; 安装到 Program Files 时应用数据写入 %LOCALAPPDATA%\VPNGateClient, 卸载时一并清理
Type: filesandordirs; Name: "{localappdata}\VPNGateClient"
{OVPN_CODE}
'@
            $iss = $iss.Replace('{VERSION}', $Version).Replace('{LANG_LINE}', $langLine).Replace('{EXE_PATH}', $exePath).Replace('{README_PATH}', $readmeLine).Replace('{XRAY_DIR}', (Join-Path $Root "tools\bundle\xray")).Replace('{OVPN_FILES}', $ovpnFilesLine).Replace('{OVPN_CODE}', $ovpnCodeSection)

            $issPath = Join-Path $Build "installer.iss"
            New-Item -ItemType Directory -Force -Path $Build | Out-Null
            # PS5.1 的 utf8 自带 BOM —— Inno Setup 6 依赖 BOM 识别 UTF-8 中文
            $iss | Out-File -FilePath $issPath -Encoding utf8

            New-Item -ItemType Directory -Force -Path $InstallerDir | Out-Null
            $r = Invoke-Native $iscc @($issPath, "/O$InstallerDir")
            $r.Output | ForEach-Object { Write-Host "  $_" }
            if ($r.ExitCode -ne 0) { Write-Die "Inno Setup 编译失败" }

            $setupPath = Join-Path $InstallerDir "AuraNarcissus_Setup.exe"
            if (Test-Path $setupPath) {
                $setupX64 = Join-Path $InstallerDir "AuraNarcissus_Setup_x64.exe"
                Copy-Item -Force -Path $setupPath -Destination $setupX64
                Write-Ok ("生成 64 位原生安装包: {0} ({1:N1} MB)" -f $setupPath, ((Get-Item $setupPath).Length / 1MB))
                Write-Ok ("同步生成副本: {0}" -f $setupX64)
            }
        }
    }

    # ---------- 完成 ----------
    Write-Step "5/5" "构建完成"
    Write-Host ""
    Write-Host "  产物清单:" -ForegroundColor White
    Write-Host "   · 绿色版单文件: $Dist\$ExeName.exe" -ForegroundColor Gray
    if (-not ($ExeOnly -or $SkipInstaller) -and (Test-Path (Join-Path $InstallerDir "AuraNarcissus_Setup.exe"))) {
        Write-Host "   · 安装程序:     $InstallerDir\AuraNarcissus_Setup.exe" -ForegroundColor Gray
    }
    Write-Host ""
    Write-Host "  提示: 分发到其他 PC 无需 Python 环境; TUN 模式需目标机管理员权限。" -ForegroundColor DarkGray
    if ($Open -and (Test-Path $Dist)) { Invoke-Item $Dist }
    exit 0
} finally {
    Pop-Location
}
