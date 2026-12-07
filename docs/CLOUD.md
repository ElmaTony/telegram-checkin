# 云服务器部署与一键迁移

支持 **Windows（带图形界面）云服务器**与 **Linux 单机常驻服务器**多账号并行自动化运行，支持从本地一键导出跨平台迁移包实现**免重新扫码、无缝保留账号配置与历史记录**，并可选择不导出任何发言语料。

## 1. 在本机导出迁移包（可选排除所有语料）

搬运到云服务器前，可在「定时与通知 -> 版本更新、并发调度与云端迁移」点击「导出云端迁移数据包」，或直接在本地项目目录执行离线导出（不访问 Telegram、不发送任何消息）。默认在 Web 工作台或命令行加 `--no-messager` 时**仅导出账号配置、离线登录会话（`localStorage`）、引用图片、历史记录与密钥，完全不包含发言预设与任何私有语料**：

```powershell
# 推荐：导出仅含已保存账号会话与签到配置的云端包（不含群聊发言预设与任何语料）
.\telegram-checkin.exe --export-data cloud-migration-bundle.zip --no-messager

# 源码环境（不含语料）：
.\.audit-venv\Scripts\python.exe app.py --export-data data/cloud-migration-bundle.zip --no-messager

# 如确需连同 data/messager.json 中的预设一并导出（注意 local-corpus.json 永不导出）：
.\.audit-venv\Scripts\python.exe app.py --export-data data/cloud-migration-bundle.zip
```

> [!IMPORTANT]
> `cloud-migration-bundle.zip` 包含你的 Telegram 登录凭据（`localStorage` 会话）、群组配置、密钥与历史记录，属高度敏感文件，请仅传至自有云服务器并在导入后按需清理。**切勿**直接把本机带 `.audit-venv`、旧缓存或 `data/local-corpus.json` 的整个源码目录强行压缩搬运（本机虚拟环境写死了绝对路径，拷贝到云端会失效，且易意外带入私密文件）。

## 2. Windows 云服务器（带图形界面）部署步骤

如果云服务器安装的是 **带图形桌面的 Windows Server / Windows 10/11**：

1. **直接解压独立包即可运行（免装 Python）**：前往 [GitHub Releases](https://github.com/ElmaTony/telegram-checkin/releases/latest) 下载 `telegram-checkin-v*-windows-x64.zip`（建议同步校验同名 `.sha256`），解压到云服务器任意目录（例如 `C:\telegram-checkin`；也可以将无语料的独立包与 `cloud-migration-bundle.zip` 一同打包传至云端，解压即用）。
2. **安装或确认浏览器、导入账号会话**（在解压目录 PowerShell 执行）：

```powershell
# 1) 首次安装免配置 Chromium 内核（若云端已安装 Edge/Chrome 并配置对应渠道可按需复用）
.\telegram-checkin.exe --install-browser

# 2) 导入本机导出的无语料账号迁移包（默认将数据存放在 %LOCALAPPDATA%\TelegramCheckin，可用 --home 指定目录）
.\telegram-checkin.exe --import-data C:\path\to\cloud-migration-bundle.zip

# 3) 只读检查环境与账号（不向 Telegram 发消息）
.\telegram-checkin.exe --doctor --browser
```

3. **确认云端网络与启动**：双击 `telegram-checkin.exe` 即可打开 Web 控制台（`http://127.0.0.1:8577`）。若云服务器直接连通 Telegram 而本机之前设置过桌面代理（如 `127.0.0.1:7890`），可在控制台「账号与规则 -> 全局默认设置」清空代理或设为 `direct`。

## 3. Linux 云服务器一键自动化部署（Ubuntu 22.04 / 24.04）

推荐 Ubuntu 22.04 / 24.04 的 x64 或 ARM64 主机。服务需要持续运行，GUI（含内置调度与热状态）与 `--schedule` 二选一。默认安装至 `/opt/telegram-checkin`，持久数据存放在 `/var/lib/telegram-checkin`。

把 `cloud-migration-bundle.zip` 上传到服务器（例如 `/tmp/cloud-migration-bundle.zip`）后，直接运行仓库提供的一键安装脚本（可自动识别 x64 / ARM64 架构、拉取并校验 `.sha256` 最新官方独立包、创建系统账号、设置目录属主以支持原地在线升级、安装 Chromium 依赖与无头内核、自动导入迁移包并适配 Linux 无头配置、启用 `systemd` 守护进程；默认安全监听 `127.0.0.1:8577`，加 `--public` 或 `--host 0.0.0.0` 时自动生成访问令牌 `CHECKIN_GUI_TOKEN`）：

```bash
curl -fsSLO https://github.com/ElmaTony/telegram-checkin/releases/latest/download/telegram-checkin-v$(curl -fsSL https://api.github.com/repos/ElmaTony/telegram-checkin/releases/latest | python3 -c "import json,sys;print(json.load(sys.stdin)['tag_name'].lstrip('v'))")-linux-$(case $(uname -m) in x86_64|amd64) echo x64;; aarch64|arm64) echo arm64;; esac).tar.gz
```

或者先下载对应独立包解压（包内 `deploy/install-cloud.sh` 即为脚本），也可直接克隆源码或从 `deploy/install-cloud.sh` 下载运行：

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
sudo bash install-cloud.sh --bundle /tmp/cloud-migration-bundle.zip
# 如需监听 0.0.0.0 配合反向代理访问并自动生成访问令牌：
# sudo bash install-cloud.sh --public --bundle /tmp/cloud-migration-bundle.zip
```

若本机未传入 `--bundle`，也可以先部署服务后通过 SSH 隧道打开 Web 控制台：
- 在空状态页或「定时与通知 -> 版本更新、并发调度与云端迁移」直接点击**「导入云端迁移数据包」**上传 `.zip`（支持 32 MB 以内、二次导入安全覆盖旧失效会话并自动归一化 Windows 图片路径与不可用的桌面浏览器渠道）；
- 或直接在「账号与规则」点击**「扫码登录 / 重新扫码」**，通过内置**无头远程网页扫码与两步验证（2FA）**完成新号/重登授权，无需在云端配置 X11/VNC。

安装并启用令牌时脚本会输出随机生成的 `CHECKIN_GUI_TOKEN`（保存在 `/etc/telegram-checkin.env`）并自动运行 `--doctor --browser` 验证无头浏览器启动状态。如需手工分步部署，见下方章节。

## 4. Linux 手动准备目录与部署

创建普通服务用户 `telegram-checkin`，让它拥有数据目录 `/var/lib/telegram-checkin`：

```bash
sudo useradd --system --user-group --home-dir /var/lib/telegram-checkin --create-home telegram-checkin
sudo install -d -o telegram-checkin -g telegram-checkin /opt/telegram-checkin
sudo install -d -o telegram-checkin -g telegram-checkin /var/lib/telegram-checkin
```

### 独立包手工部署

解压至 `/opt/telegram-checkin`，保留完整目录。在该目录执行：

```bash
sudo ./telegram-checkin --install-browser-deps
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin ./telegram-checkin --install-browser
# 若有从本机导出的迁移数据包，先安全导入并自动适配 Linux 参数：
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin ./telegram-checkin --import-data /tmp/cloud-migration-bundle.zip
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin ./telegram-checkin --doctor --browser
```

### 源码部署

在 `/opt/telegram-checkin` 安装：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
sudo .venv/bin/python -m playwright install-deps chromium
sudo -u telegram-checkin env PLAYWRIGHT_BROWSERS_PATH=/var/lib/telegram-checkin/data/browsers .venv/bin/python -m playwright install chromium
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin .venv/bin/python app.py --import-data /tmp/cloud-migration-bundle.zip
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin PLAYWRIGHT_BROWSERS_PATH=/var/lib/telegram-checkin/data/browsers .venv/bin/python app.py --doctor --browser
```

> 如未使用 `--bundle` 迁移会话，在无头服务器直接打开 Web 控制台「账号与规则」点击「扫码登录」即可通过浏览器弹窗完成远程二维码扫描与两步验证（2FA）登录，也可在 X11/VNC 环境运行 `./telegram-checkin --login 账号名`；导入了迁移包的账号首次启动会自动离线注入恢复 `localStorage`，二次导入可安全覆盖旧失效会话。服务器需能直连或通过 `web_proxy` 访问 Telegram；导入时来自原 Windows 本机无法连通的回环代理、`msedge` / 缺失的 `chrome` 渠道与相对图片反斜杠路径会被自动适配。

## 5. 常驻运行、SSH 访问与多账号并行

独立包与源码均附带了配置了 `Restart=always` 的 `deploy/` 服务模板（支持异常自恢复及自动更新后的自动重启）：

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

打开 [http://127.0.0.1:8577](http://127.0.0.1:8577)（若启用了访问令牌，支持在输入窗勾选「记住访问令牌」或通过 `#token=你的令牌` 一次性导入并自动从地址栏抹除，随时可在顶栏点击「锁定工作台」清除记忆令牌）：
- 可在「群聊发言」为多个不同账号同时启动独立发言任务（或设置多个跨账号并发预约，`messager_max_concurrency` 同时控制发言、多账号签到与体检的并发浏览器上限，默认 `3`；1–2G 内存云主机建议设为 `1–2`）。
- 可在「定时与通知 -> 版本更新、并发调度与云端迁移」开启**未确认会话延迟自动只读补查**、**发言熔断微信通知**、**服务中断自动断点续发**、执行**环境与网络自检**（检查 Chromium、磁盘、可用内存与 Telegram Web 延时）以及**自动检查/应用升级**（强制校验 `.sha256` 与 manifest 哈希，预检目录写权限并保留用户数据，systemd 下自动重启并在前端平滑自动重连刷新）。

> 非回环对外监听（如 `0.0.0.0`）时**必须**配置 `CHECKIN_GUI_TOKEN` 并建议前置 HTTPS 反向代理。同一账号切勿在多台主机同时调度。

## 6. 上线验收与日常巡检

上线前依次确认：

1. `--doctor --browser --network` 通过（headless Chromium 启动与 Telegram Web 网络连通均正常），或在控制台点击「环境与网络自检」查看通过项与内存/磁盘余量。
2. 对各个账号运行一次只读体检 `--probe`，核实迁移或远程扫码会话已直接登录且群聊与话题可达。
3. Server酱测试通知已在微信顺利送达（推荐同步开启「群聊发言触发风控熔断或异常中断时推送微信」）。
4. 定时计划触发正常，多账号独立发言及自动更新检查状态无报错：

```bash
# 秒级只读巡检本地配置、登录状态、今日结果与计划（不启动浏览器）
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin /opt/telegram-checkin/telegram-checkin --status
# 查看最新状态与检查更新
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin /opt/telegram-checkin/telegram-checkin --check-update
# 查看运行日志
sudo journalctl -u telegram-checkin -n 100 --no-pager
```
