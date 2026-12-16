# 云服务器部署与一键迁移

支持 **Windows（带图形界面）云服务器**与 **Linux 单机常驻服务器**多账号并行自动化运行，支持从本地并行离线导出跨平台精简迁移包或开箱即用部署包，实现**免重新扫码、无缝保留账号配置与防重发账本**，并可自由排除发言语料与历史记录。

## 1. 在本机导出精简迁移包或开箱即用包

搬运到云服务器前，可在「定时与通知 -> 云端更新与数据迁移」点击「导出云端迁移数据包」，或在本地目录执行并行离线导出（不访问 Telegram、不发送任何消息，自动按 SHA-256 去重引用图片并剥离冗余对话缓存与终态语料副本）：

```powershell
# 推荐：导出仅含已保存账号会话与签到配置的精简云端包（不含发言语料与历史记录 CSV，体积仅数十 KB）
.\telegram-checkin.exe --export-data cloud-migration-bundle.zip --no-messager --no-history

# 源码环境（不含语料，保留历史记录 CSV）：
.\.audit-venv\Scripts\python.exe app.py --export-data data/cloud-migration-bundle.zip --no-messager

# 只读校验迁移包完整性并查看账号与已登录会话摘要：
.\.audit-venv\Scripts\python.exe app.py --inspect-bundle data/cloud-migration-bundle.zip

# 进阶：直接生成纯净无锁的 Windows 云服务器开箱即用包（含独立程序、离线会话、自适配启动与开机自启脚本，约 51 MB）
.\.audit-venv\Scripts\python.exe app.py --pack-cloud-ready data/TelegramCheckin-Windows-Cloud-Ready.zip --app-dir C:\path\to\portable-app --no-messager
```

> [!IMPORTANT]
> 迁移包与开箱即用包内含你的 Telegram 离线登录凭据（`localStorage` 会话）、群组配置与密钥，属高度敏感文件，请仅加密传至自有云服务器并在导入后按需清理中转文件。`data/local-corpus.json` 私有分类语料库永不随任何云端包导出。

## 2. Windows 云服务器（带图形界面）部署步骤

如果云服务器安装的是 **带图形桌面的 Windows Server / Windows 10/11**，有两种一键上线方式：

### 方式 A：使用 `--pack-cloud-ready` 开箱即用包（最快）
1. 将本机生成的 `TelegramCheckin-Windows-Cloud-Ready.zip` 解压到云服务器英文目录（如 `C:\TelegramCheckin`）。
2. 双击 `Start-GUI.bat`：
   - 脚本会自动执行 `--adapt-cloud`（若原电脑设置了 `127.0.0.1` 代理而云服务器未监听该端口，会自动清除全局与账号级固定回环代理配置并恢复系统／本地端口自动探测，并按云服务器内存自动收敛安全并发数与启用 `low_resource_mode` 轻量省资源内核模式）；
   - 若尚未内置浏览器，首次启动会通过 `--install-browser --no-shell --if-missing` 仅在缺失时按需下载**单内核精简版 Chromium**（免下载约 120 MB 重复无头壳，避免反复误触发下载）；启动时还会自动关闭 Windows CMD `QuickEdit` 点击冻结挂起模式并启用 `gui.lock` 单实例守卫防多开锁冲突；
   - 自动在 `http://127.0.0.1:8577` 打开控制台并托管每日全链路定时计划（发言自动避让签到锁、瞬时 0 发送故障自动补试、未确认项只读补查、当日断点自动接续发言）。
3. 无人值守后台与开机自启：
   - 后台纯无头运行可直接使用 `Run-Headless-Service.bat`（自动注入 `CHECKIN_NO_BROWSER=1` 禁弹窗、执行 `--adapt-cloud --headless` 启用无头与省资源模式并常驻）；
   - 右键以管理员身份运行 `Install-AutoStart-Task.bat`（搭配同级 `Install-AutoStart-Task.ps1`），默认注册**系统开机 30 秒后后台无头自启**（无需人工 RDP 登录、已通过 `ExecutionTimeLimit=PT0S` 解除计划任务默认 72 小时强杀限制并配置失败自动重启；如需仅在桌面登录后触发可传参 `Install-AutoStart-Task.bat /logon`），另可双击 `Probe-Accounts-ReadOnly.bat` 只读核验免扫码登录状态。

### 方式 B：官方独立包 + 迁移数据包
1. 前往 [GitHub Releases](https://github.com/ElmaTony/telegram-checkin/releases/latest) 下载 `telegram-checkin-v*-windows-x64.zip`（建议同步校验 `.sha256`）解压至 `C:\telegram-checkin`。
2. 在解压目录 PowerShell 执行：

```powershell
# 1) 安装单内核 Chromium（省去重复 headless_shell 体积）
.\telegram-checkin.exe --install-browser --no-shell

# 2) 导入迁移包（自动适配失效回环代理、缺失渠道与低配主机并发上限）
.\telegram-checkin.exe --import-data C:\path\to\cloud-migration-bundle.zip

# 3) 只读检查环境、无头浏览器与 Telegram Web 连通性
.\telegram-checkin.exe --doctor --browser --network
```

## 3. Linux 云服务器一键自动化部署（Ubuntu 22.04 / 24.04）

推荐 Ubuntu 22.04 / 24.04 的 x64 或 ARM64 主机。服务需要持续运行，GUI（含内置调度与热状态）与 `--schedule` 二选一。默认安装至 `/opt/telegram-checkin`，持久数据存放在 `/var/lib/telegram-checkin`。

把 `cloud-migration-bundle.zip` 上传到服务器（如 `/tmp/cloud-migration-bundle.zip`）后运行一键安装脚本：脚本会自动识别架构、拉取并校验 `.sha256` 最新独立包、默认仅安装**轻量无头 Chromium 内核（`--only-shell`，立省约 200 MB 下载与 400 MB+ 磁盘）**、自动导入迁移包并适配云端参数、执行 `--doctor --browser --network` 全检、注册带 `OOMScoreAdjust` 保护的 `systemd` 服务，并在启动后完成本地 HTTP `/api/status` 握手验收：

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
sudo bash install-cloud.sh --bundle /tmp/cloud-migration-bundle.zip
# 1~2G 低内存无 Swap 主机推荐同步创建 2GB Swap 防峰值内存溢出：
# sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-migration-bundle.zip
# 如需公网/局域网监听（自动生成访问令牌 CHECKIN_GUI_TOKEN）：
# sudo bash install-cloud.sh --public --bundle /tmp/cloud-migration-bundle.zip
```

若未传入 `--bundle`，也可在部署完成后通过 SSH 隧道打开 Web 控制台：
- 在空状态页或「定时与通知 -> 版本更新、并发调度与云端迁移」直接点击**「导入云端迁移数据包」**上传 `.zip`（支持 32 MB 以内、二次导入覆盖旧会话并自动适配云主机环境）；
- 或直接在「账号与规则」点击**「扫码登录 / 重新扫码」**，通过内置**无头远程网页扫码与两步验证（2FA）**完成新号授权，无需 X11/VNC。

## 4. Linux 手动准备目录与部署

创建普通服务用户 `telegram-checkin`，让它拥有程序目录与数据目录：

```bash
sudo useradd --system --user-group --home-dir /var/lib/telegram-checkin --create-home telegram-checkin
sudo install -d -o telegram-checkin -g telegram-checkin /opt/telegram-checkin
sudo install -d -o telegram-checkin -g telegram-checkin /var/lib/telegram-checkin
```

### 独立包手工部署

解压至 `/opt/telegram-checkin`，保留完整目录。在该目录执行：

```bash
sudo ./telegram-checkin --install-browser-deps
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin ./telegram-checkin --install-browser --only-shell
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin ./telegram-checkin --import-data /tmp/cloud-migration-bundle.zip
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin ./telegram-checkin --doctor --browser --network
```

### 源码部署

在 `/opt/telegram-checkin` 安装：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
sudo .venv/bin/python -m playwright install-deps chromium
sudo -u telegram-checkin env PLAYWRIGHT_BROWSERS_PATH=/var/lib/telegram-checkin/data/browsers .venv/bin/python -m playwright install --only-shell chromium
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin .venv/bin/python app.py --import-data /tmp/cloud-migration-bundle.zip
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin PLAYWRIGHT_BROWSERS_PATH=/var/lib/telegram-checkin/data/browsers .venv/bin/python app.py --doctor --browser --network
```

## 5. 常驻运行、SSH 访问与多账号并行

独立包与源码均附带了配置 `Restart=always` 的 `deploy/` 服务模板（支持异常自恢复及在线更新后的平滑自动重启）：

```bash
sudo cp deploy/telegram-checkin.env.example /etc/telegram-checkin.env
sudo chmod 600 /etc/telegram-checkin.env
sudo cp deploy/telegram-checkin-portable.service /etc/systemd/system/telegram-checkin.service
# 源码方式改用：sudo cp deploy/telegram-checkin.service /etc/systemd/system/telegram-checkin.service
sudo systemctl daemon-reload
sudo systemctl enable --now telegram-checkin
```

通过 SSH 隧道在本地浏览器安全访问控制台：

```bash
ssh -L 8577:127.0.0.1:8577 用户@服务器
```

打开 [http://127.0.0.1:8577](http://127.0.0.1:8577)（手机浏览器可直接访问 `/m` 或点击桌面顶栏「手机遥控」生成扫码接入链接；支持在回环提示内一键开启 `0.0.0.0` 监听并生成记住 `gui_token`——即便当前正在执行签到或发言任务也可先落盘保存并在空闲或重启后生效、点击「探测公网 IP」绕过代理获取云主机公网地址并「保存为默认地址」持久化到 `gui_public_url`、识别反向代理域名、过滤 TUN 虚拟网卡网段，并支持 `#token=你的令牌` 一次性导入并抹除地址栏、顶栏一键锁定；如手机报 `ERR_CONNECTION_REFUSED`，请按弹窗指引检查公网 IP、服务监听、防火墙/`firewalld`/云安全组放行与手机代理绕过；Windows 云服务器运行 Clash 等代理时建议采用「系统代理」模式而非 TUN 全局路由以免劫持入站回包，并适当降低订阅自动更新频率以免频繁重载内核中断代理；若使用了 systemd `CHECKIN_GUI_HOST` 环境变量锁定，则修改 `/etc/telegram-checkin.env` 并重启服务）。`install-cloud.sh` 支持跳过代理直连本机探活，探活失败自动回滚并拉起旧版本服务，systemd 模板启用 `StateDirectoryMode=0700`：
- 可在「账号与规则」为每个账号与群聊独立启停或指定**单账号独立网络代理（`web_proxy`）**，并在「群聊发言」为多个不同账号同时启动独立发言任务；**最晚停止时间（`stop_time`）直接保存在方案配置内**，在手动启动、预约、签到联动、暂停微调（可动态调整或清空）与意外中断后自动退避重连续发（覆盖 0 条发前瞬断与开机自愈）下全链路统一生效（`messager_max_concurrency` 同时控制发言、多账号签到与体检并发上限；1–2G 内存云主机在导入或执行 `--adapt-cloud` 时会自动收敛为 `1–2`）。暂停发言任务时可直接于任务卡内联修改剩余发送数量、停止时间、节奏与切换已上传的 `.txt` 语料库；导出云端迁移包时如勾选保留群聊发言数据，将自动校验并同步打包 `data/corpus_txt/` 目录下的多份大型语料 TXT。
- 可在「定时与通知」点击顶部**「一键套用低配云端推荐配置」**一键启用轻量省资源浏览器模式、单并发保护与全链路容错闭环；或点击**「测通 Telegram / GitHub 代理」**实时校验当前节点及系统代理是否畅通（所有连接 Telegram 的后台与手动任务亦会在启动浏览器前自动预检代理：融合操作系统证书库与内置 `certifi` CA 链，如遇云主机本地 Python 缺少根证书引发校验报错则自动执行只读二段复核并在确认网络畅通后提示交由 Chromium 独立校验，兼容 Windows 开机自启 `SYSTEM` 身份跨会话读取已登录用户的系统代理、本机 PAC、TUN 双栈直连及常见本地端口；亦可按需在「账号与规则 → 全局设置」勾选 `skip_proxy_preflight` 跳过预检直接由浏览器尝试连接）。更新卡片支持**「检查新版本 → 一键安装并重启」**（自动优先复用系统／环境变量代理及本机常见端口含 HTTP/HTTPS/SOCKS5 下载，即便网页 `web_proxy` 设为 `direct` 仍会尝试活跃代理加速；支持随时取消、强制刷新检查与通道／网速／ETA 实时显示；后台异步校验 `.sha256` 与清单，在 Linux `systemd` 支持排空重连平滑升级，在 Windows 自动切换为退出后独立无锁外部替换器清理残留同目录进程并完成原子替换与 `VERSION` 校验，替换失败完整回滚保留原版本并在 `logs/updater-swap.log` 记录详情与提供重试引导）。
- 若服务器或本地环境需要明确指定更新下载网络通道，可在 `config.yaml` 中配置 `auto_update.proxy`（支持 `http://...`、`socks5h://...` 或显式 `direct`）。

> 除 `127.0.0.1`、`localhost`、`::1` 外的任意监听地址（含 `0.0.0.0`）均强制要求配置 `gui_token` 或 `CHECKIN_GUI_TOKEN` 环境变量，并建议前置 HTTPS 反向代理。云端在线导入数据包会自动保留原监听令牌、刷新内存发言配置并执行 `0o600` 密钥权限保护。同一账号切勿在多台主机同时调度。

## 6. 上线验收与日常巡检

上线前依次确认：

1. `--doctor --browser --network` 通过，或在控制台点击「环境与网络自检」／「测通 Telegram / GitHub 代理」确认无异常项。
2. 对各个账号运行一次只读体检 `--probe`，核实迁移会话已离线注入登录且群聊与话题可达。
3. Server酱测试通知已在微信顺利送达。
4. 日常巡检命令：

```bash
# 秒级只读巡检本地配置、登录态、待注入离线会话、今日结果与计划（不启动浏览器）
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin /opt/telegram-checkin/telegram-checkin --status
# 检查可用新版本
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin /opt/telegram-checkin/telegram-checkin --check-update
# 查看运行日志
sudo journalctl -u telegram-checkin -n 100 --no-pager
```
