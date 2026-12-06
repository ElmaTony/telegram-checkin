# 云服务器部署与一键迁移

支持 Linux 单机常驻与多账号并行自动化运行，支持从本地 Windows / macOS 一键导出跨平台迁移包实现**免重新扫码、无缝保留配置、历史记录与群聊自定义语料**。

推荐 Ubuntu 22.04 / 24.04 的 x64 或 ARM64 主机。服务需要持续运行，GUI（含内置调度与热状态）与 `--schedule` 二选一。默认安装至 `/opt/telegram-checkin`，持久数据存放在 `/var/lib/telegram-checkin`。

## 1. 在本机导出跨平台迁移包（含已登录会话与自定义语料）

用户的自定义发言语料保存在本地被忽略目录中的 `data/messager.json`（不进入 GitHub 公开仓库），账号登录凭据位于 Chromium profile。搬运到云服务器前，可直接在本地项目目录执行离线导出（不访问 Telegram、不发送任何消息）：

```powershell
# Windows 独立包：
.\telegram-checkin.exe --export-data cloud-migration-bundle.zip

# Windows 源码环境（或点击工作台「定时与通知 -> 导出云端迁移数据包」）：
python app.py --export-data data/cloud-migration-bundle.zip
```

> [!IMPORTANT]
> `cloud-migration-bundle.zip` 包含你的 Telegram 登录凭据（`localStorage` 会话）、群组配置、自定义语料、密钥与历史记录，属高度敏感文件，请仅通过加密方式（如 `scp`）传至自有云服务器并在导入后按需清理中转压缩包。请勿直接打包 Windows 下的 Chromium Profile 或项目目录强行解压到 Linux，原因包括二进制格式、浏览器缓存锁路径差异，以及本地 Windows 回环代理不可达等问题。

## 2. 一键自动化部署（推荐）

把 `cloud-migration-bundle.zip` 上传到服务器（例如 `/tmp/cloud-migration-bundle.zip`）后，直接运行仓库提供的一键安装脚本（可自动识别 x64 / ARM64 架构、拉取并校验 `.sha256` 最新官方独立包、创建系统账号、安装 Chromium 依赖与无头内核、自动导入迁移包并适配 Linux 无头配置、生成安全访问令牌及启用 `systemd` 守护进程）：

```bash
curl -fsSLO https://github.com/ElmaTony/telegram-checkin/releases/latest/download/telegram-checkin-v$(curl -fsSL https://api.github.com/repos/ElmaTony/telegram-checkin/releases/latest | python3 -c "import json,sys;print(json.load(sys.stdin)['tag_name'].lstrip('v'))")-linux-$(case $(uname -m) in x86_64|amd64) echo x64;; aarch64|arm64) echo arm64;; esac).tar.gz
```

或者先下载对应独立包解压（包内 `deploy/install-cloud.sh` 即为脚本），也可直接克隆源码或从 `deploy/install-cloud.sh` 下载运行：

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
sudo bash install-cloud.sh --bundle /tmp/cloud-migration-bundle.zip
```

导入完成后脚本会输出随机生成的控制台访问令牌 `CHECKIN_GUI_TOKEN`（保存在 `/etc/telegram-checkin.env`）并自动运行 `--doctor --browser` 验证无头浏览器启动状态。如需手工分步部署，见下方章节。

## 3. 手动准备目录与部署

创建普通服务用户 `telegram-checkin`，让它拥有数据目录 `/var/lib/telegram-checkin`：

```bash
sudo useradd --system --user-group --home-dir /var/lib/telegram-checkin --create-home telegram-checkin
sudo install -d /opt/telegram-checkin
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

> 如未使用 `--bundle` 迁移会话而需在无头服务器新登录账号，可使用临时 X11 转发 / 本机 VNC 运行 `CHECKIN_HOME=/var/lib/telegram-checkin ./telegram-checkin --login 账号名`；导入了迁移包的账号首次无头启动会自动离线注入恢复 `localStorage`，无需重扫。服务器需能直连或通过服务器自身 `web_proxy` 访问 Telegram；导入时来自原 Windows 本机无法连通的回环代理与 `msedge` 渠道设置会被自动清除。

## 4. 常驻运行、SSH 访问与多账号并行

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

打开 [http://127.0.0.1:8577](http://127.0.0.1:8577)：
- 可在「群聊发言」为多个不同账号同时启动独立发言任务（或设置多个跨账号并发预约，`messager_max_concurrency` 控制并发浏览上限，默认 `3`）。
- 可在「定时与通知 -> 版本更新、并发调度与云端迁移」开启**未确认会话延迟自动只读补查**、**发言熔断微信通知**、**服务中断自动断点续发**以及**自动检查/应用升级**（强制校验 `.sha256` 与 manifest 哈希，保留用户数据，systemd 下空闲升级后自动退出重启加载新版本）。

> 非回环对外监听（如 `0.0.0.0`）时**必须**配置 `CHECKIN_GUI_TOKEN` 并建议前置 HTTPS 反向代理。同一账号切勿在多台主机同时调度。

## 5. 上线验收与手工升级

上线前依次确认：

1. `--doctor --browser` 通过（headless Chromium 实际启动正常）。
2. 对各个账号运行一次只读体检 `--probe`，核实迁移会话免扫码已直接登录且群聊与话题可达。
3. Server酱测试通知已在微信顺利送达（推荐同步开启「群聊发言触发风控熔断或异常中断时推送微信」）。
4. 定时计划触发正常，多账号独立发言及自动更新检查状态无报错：

```bash
# 查看最新状态与检查更新
sudo -u telegram-checkin env CHECKIN_HOME=/var/lib/telegram-checkin /opt/telegram-checkin/telegram-checkin --check-update
# 查看运行日志
sudo journalctl -u telegram-checkin -n 100 --no-pager
```
