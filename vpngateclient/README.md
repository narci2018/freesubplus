# VPN Gate 住宅高匿节点聚合客户端 (Desktop & CLI Client)

专为 `freesubplus` 住宅节点池打造的轻量级 VPN 客户端。
支持 **双模式代理**（TUN 全局接管 / 系统代理）、**一键打包成独立 EXE 安装程序**，
可分发到任意 Windows PC 运行，无需 Python 环境。

---

## 🌟 核心特性

1. **多级全球 CDN 加速订阅**
   - jsDelivr → GitHub Raw → 本地探针服务 三级容灾拉取节点。
2. **双代理模式**
   - 🌐 **TUN 全局接管**：OpenVPN `redirect-gateway` 接管全部系统流量（所有软件走 VPN，需管理员权限）。
   - 🖥️ **系统代理**：内置本地 HTTP 代理网关 (127.0.0.1:18119)，绑定 TAP 网卡出站，浏览器等走系统代理的软件生效；**不改路由表**，普通窗口即可运行。
3. **全流程上游前置代理支持 (Upstream Proxy)**
   - 测延迟/测速/OpenVPN 拨号 均可经 `127.0.0.1:10808` 等 SOCKS5/HTTP 代理中转。
4. **毫秒级并发延迟探活 (Ping)** 与 **真实网络测速 (Speed Test)**。
5. **原生 OpenVPN 引擎智能接管**：自动探测 OpenVPN 可执行文件，一键连接/断开，支持进程残留兜底清理。
6. **双模式运行**：桌面 GUI（深色主题）与全功能 CLI。
7. **一键打包分发**
   - `powershell -ExecutionPolicy Bypass -File .\build.ps1` → 生成 `VPNGateClient.exe` 绿色版 + Inno Setup 安装程序
   - 或 `python vpngate_client/build_installer.py`（等价的 Python 版）

---

## 🚀 快速启动

### 1. 源码运行（开发者）

```bash
pip install -r requirements.txt
python main.py           # 启动 GUI
python main.py --list    # CLI 列出节点
```

### 2. 打包成独立 EXE / 安装程序（推荐）

Windows 11 / PowerShell 一键构建（自动定位 Python、自动补装 pyinstaller、自动下载中文安装向导语言文件）:

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1              # 完整: EXE + 安装程序
powershell -ExecutionPolicy Bypass -File .\build.ps1 -ExeOnly     # 仅绿色版 EXE
powershell -ExecutionPolicy Bypass -File .\build.ps1 -InstallInno # 缺 Inno Setup 时自动 winget 安装
powershell -ExecutionPolicy Bypass -File .\build.ps1 -Open        # 构建后打开 dist 目录
```

或等价的 Python 版:

```bash
pip install -r requirements.txt
python vpngate_client/build_installer.py
```

产物:
- `dist/VPNGateClient.exe` — 绿色版单文件，拷贝到任何 Windows PC 即可双击运行
- `dist/installer/VPNGateClient_Setup.exe` — 标准安装程序（自动捆绑 OpenVPN 核心，目标机安装后即可直接连接；如需自备可加 `-SkipOpenVpn`）

构建机网络受限时可用 `OVPN_PROXY` 环境变量经代理下载 OpenVPN MSI:

```powershell
$env:OVPN_PROXY = "socks5h://127.0.0.1:10808"   # 可选
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

安装后可用 `python main.py --doctor` 或 GUI 启动时的体检日志确认依赖完整性。

### 3. CLI 常用指令

```bash
python main.py --list                       # 查看节点列表
python main.py --ping-all                   # 全量测延迟并排序
python main.py --best                       # 推荐最优节点
python main.py --speed                      # 网络测速
python main.py --connect 3                  # TUN 全局接管模式连接 (索引 3)
python main.py --connect 3 --system-proxy   # 系统代理模式连接
python main.py --proxy 127.0.0.1:10808 --ping-all
python main.py --no-proxy --ping-all
```

---

## 🔌 代理模式说明

| 模式 | 原理 | 权限 | 适用场景 |
|------|------|------|----------|
| TUN 全局接管 | OpenVPN `redirect-gateway def1` 修改默认路由 | 管理员 | 所有软件走 VPN |
| 系统代理 | 本地 HTTP 代理 (18119) + WinINET 系统代理 | 普通用户 | 仅浏览器/遵循系统代理的程序 |

GUI 顶部提供单选切换；CLI 通过 `--tun` / `--system-proxy` 指定。

---

## 📋 OpenVPN 引擎依赖说明

连接功能依赖本地安装的 OpenVPN 客户端核心。程序会自动检测：
- `PATH` 环境变量中的 `openvpn` / `openvpn.exe`
- `C:\Program Files\OpenVPN\bin\openvpn.exe`
- `C:\Program Files (x86)\OpenVPN\bin\openvpn.exe`

[OpenVPN Community 客户端下载](https://openvpn.net/community-downloads/)

> 目标 PC 需预先安装 OpenVPN（自带 TAP 虚拟网卡驱动）。

---

## 🐛 v2.0 相对 v1.x 的 Bug 修复清单

| # | 旧版问题 | 修复 |
|---|---------|------|
| 1 | OpenVPN 日志线程直接操作 Tk 控件，偶发并发崩溃 | 所有 UI 更新统一走 `root.after(0, ...)` |
| 2 | `batch_ping` 的 `completed += 1` 无锁，进度可能不准 | 加 `threading.Lock` 保护计数 |
| 3 | 并发调用 `connect/disconnect` 产生僵尸 OpenVPN 进程 | `RLock` 全程持锁 + `proc.wait()` 回收 |
| 4 | 导出的 `.ovpn` 内含指向本机临时目录的 `auth-user-pass` 行 | 新增 `with_auth_file=False` 干净导出模式 |
| 5 | 生成 ovpn 时未写凭证文件内容 | 生成时同步写入 `vpn/vpn` 凭证文件 |
| 6 | 未注入 `block-outside-dns`，Windows 下可能 DNS 泄漏 | TUN 模式自动注入 |
| 7 | 缺 `auth-nocache`，密码驻留内存 | 已添加 |
| 8 | GUI 失败静默无日志 | 新增 `logs/client_YYYYMMDD.log` 文件日志 |
| 9 | `_on_close` 只在 `active_process` 存在时提示，系统代理可能残留 | 关窗时同时清理系统代理 + 本地代理 |
| 10 | 进程退出后 `active_process` 不清空 | 日志线程结束时置 `None` |
