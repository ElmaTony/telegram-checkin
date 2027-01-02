<div align="center">
  <img src="docs/assets/icon.svg" width="72" alt="Telegram Checkin 图标">

  <h1>Telegram Checkin</h1>

  <p>
    <strong>简体中文</strong> · <a href="README_EN.md">English</a>
  </p>

  <p><strong>免申请 API 的个人多账号 Telegram 自动签到工具</strong></p>
  <p>扫码一次持久登录，支持网页工作台、手机遥控与云服务器 7×24 无人值守运行。</p>

  <p>
    <a href="#下载与快速开始"><strong>下载 v1.20.0</strong></a> ·
    <a href="#主要特性">主要特性</a> ·
    <a href="#界面预览">界面预览</a> ·
    <a href="#云服务器部署与迁移">云端部署</a> ·
    <a href="#常用命令">常用命令</a> ·
    <a href="#常见问题">常见问题</a> ·
    <a href="CHANGELOG.md">更新记录</a>
  </p>

  <p>
    <a href="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml"><img src="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml/badge.svg" alt="Build"></a>
    <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab" alt="Python 3.11+">
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-4a607a" alt="Windows | macOS | Linux">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-CC%20BY--NC%204.0-137347" alt="CC BY-NC 4.0 License"></a>
  </p>

  <br>

  <img src="docs/assets/workbench.png" width="880" alt="Telegram Checkin 签到工作台界面">

  <p><sub>图示均为匿名示例数据 · 内置日间与夜间双主题</sub></p>
</div>

---

## 主要特性

- **免 API、扫码即用**：直接驱动独立的 Telegram 网页版会话，无需申请 `api_id` / `api_hash`；支持桌面弹窗扫码、无头服务器网页扫码（含两步验证）与离线迁移免重扫。
- **支持多种签到方式**：涵盖文字、斜杠口令、口令＋按钮、仅按钮、图片＋文字、仅图片及多步组合；适配普通群、只读频道、私聊机器人与论坛话题群，并支持多群「共用签到系统」防止重复触发。
- **严谨防重发与只读补查**：清晰区分「已确认」「待核对」「失败」，只采信明确归属于本账号的机器人回复或弹窗；状态未确认时优先用「只读补查」回看历史，绝不盲目重发。
- **云端草稿无损保护**：进入会话前自动备份输入框原有草稿并清空，执行结束后无论成功、失败还是中途取消都会原样恢复并由 Telegram 云端同步；若无法可靠恢复会保留本地备份并醒目提醒。
- **无人值守定时与微信通知**：支持自定义时区每日定时签到、错过自动补跑、低配 1–2 GB 云主机省资源模式、Server酱微信结果汇总及一键在线升级。
- **手机遥控与群聊定时发言**：内置免安装手机端页面 `/m`（桌面顶栏扫码直达），同时提供可选的多账号群聊定量/定时发言、每分钟限速、暂停微调与发后自动撤回功能。

---

## 下载与快速开始

当前版本：**v1.20.0**。Windows 提供免装 Python 的独立发行包（解压后仅需安装一次浏览器内核即可使用）；Linux 与 macOS 用户请下载源码包或克隆仓库通过 Python 3.11+ 运行。

| 适用平台 | 下载链接 | 校验文件 |
| --- | --- | --- |
| **Windows x64 独立版** | [`telegram-checkin-v1.20.0-windows-x64.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0-windows-x64.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0-windows-x64.zip.sha256) |
| **完整源码包（全平台）** | [`telegram-checkin-v1.20.0.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0.zip.sha256) |

[最新发行版](https://github.com/ElmaTony/telegram-checkin/releases/latest) · [全部历史版本](https://github.com/ElmaTony/telegram-checkin/releases)

<details>
<summary>查看 SHA-256 文件校验方法</summary>

```powershell
# Windows (PowerShell)
Get-FileHash .\telegram-checkin-v1.20.0-windows-x64.zip -Algorithm SHA256
```

```bash
# Linux / macOS
sha256sum -c telegram-checkin-v1.20.0.zip.sha256
# macOS 也可用：shasum -a 256 -c telegram-checkin-v1.20.0.zip.sha256
```

</details>

### 1. 启动工作台

解压 Windows 独立版并保持目录结构完整，首次运行先安装浏览器内核，再启动服务：

```powershell
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

打开浏览器访问 **[http://127.0.0.1:8577](http://127.0.0.1:8577)** 即可开始使用；手机端可通过顶栏「**手机遥控**」扫码访问 **`/m`**。

<details>
<summary>从源码运行（Linux / macOS / Windows，需 Python 3.11+）</summary>

```bash
git clone https://github.com/ElmaTony/telegram-checkin.git
cd telegram-checkin
```

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe app.py --install-browser --no-shell
.\.venv\Scripts\python.exe app.py
```

```bash
# Linux / macOS
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python app.py --install-browser
# Linux 如提示缺少浏览器系统库，可先运行：sudo .venv/bin/python -m playwright install-deps chromium
.venv/bin/python app.py
```

</details>

### 2. 四步完成配置

1. **添加账号并扫码登录**：在「账号与规则」中新建账号并保存，通过本地弹窗或网页扫码登录（也可以直接导入已有迁移包免扫码）。
2. **选择会话与签到方式**：从会话列表中勾选群组、频道或机器人（论坛群会自动读取话题列表），设置签到文字、按钮或图片规则。
3. **试跑并查看结果**：回到「签到工作台」点击执行或只读体检，在右侧详情栏查看机器人回复、判定依据与草稿状态。
4. **开启每日定时与通知**：在「定时与通知」设定执行时间与时区，按需填写 Server酱 `SendKey` 接收每日微信推送。

> [!NOTE]
> 运行设备需具备访问 Telegram Web 的网络或代理条件；程序会自动识别系统代理与常见本地代理，也支持在网页内为全局或单个账号单独配置代理。

---

## 界面预览

### 定时计划、云端运维与通知配置

<img src="docs/assets/automation.png" width="880" alt="定时与云端全链路配置界面">

<details>
<summary>展开查看：论坛话题选择弹窗</summary>

<br>

<img src="docs/assets/topic-picker.png" width="880" alt="论坛话题选择弹窗">

</details>

---

## 云服务器部署与迁移

可以把本机已登录的账号和规则一键打包迁往 Windows 或 Linux 云主机，免去在服务器重新扫码，并针对 1–2 GB 低配云主机做好省资源优化。

1. **在本机导出迁移包**：
   ```powershell
   .\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history
   ```
   也可以在网页端「定时与通知」页面直接点击导出，或使用 `--pack-cloud-ready` 生成自带启动与开机自启脚本的 Windows 云端开箱包。
2. **在云服务器部署**：
   - **Windows 云服务器**：解压独立版后在网页端上传导入 `cloud-bundle.zip`（或运行 `.\telegram-checkin.exe --import-data cloud-bundle.zip`），随后在「定时与通知」点击「一键套用低配云端推荐配置」。
   - **Linux 云服务器（Ubuntu 22.04 / 24.04）**：使用一键脚本自动安装轻量无头浏览器、导入迁移包并注册后台服务：
     ```bash
     curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
     sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
     ```
3. **远程访问**：推荐通过 SSH 端口转发访问（`ssh -L 8577:127.0.0.1:8577 user@server`），或开启访问令牌后使用手机遥控 `/m`。

完整步骤、代理配置与排障说明请查看 **[云服务器部署指南](docs/CLOUD.md)**。

---

## 常用命令

源码模式下使用 `python app.py`，独立发行版使用 `.\telegram-checkin.exe`（或 `./telegram-checkin`）。

| 命令 | 用途 |
| --- | --- |
| *(无参数)* / `--gui` | 启动网页工作台与内置定时服务（默认 `http://127.0.0.1:8577`） |
| `--schedule` | 仅启动命令行后台定时服务（与 `--gui` 二选一，勿同时运行） |
| `--run [--account 账号名]` | 立即执行一轮签到后退出 |
| `--recheck [--account 账号名]` | 只读补查今日待核对的会话，绝不重复发送 |
| `--probe [--account 账号名]` | 只读体检登录态、目标群与话题可达性，不发送消息 |
| `--status` | 离线输出当前版本、账号登录态、今日进度与调度摘要 |
| `--doctor [--browser] [--network]` | 检查运行环境、无头浏览器启动与 Telegram 网络连通性 |
| `--install-browser [--only-shell \| --no-shell]` | 下载浏览器内核（无头服务器推荐 `--only-shell`，桌面单内核推荐 `--no-shell`） |
| `--export-data` / `--import-data` | 导出或导入跨平台离线迁移包 |
| `--check-update` / `--update` | 检查并在线升级至最新正式版 |
| `--home <目录>` | 指定自定义数据存储目录 |

更多规则字段与高级选项说明请查看 **[配置与判定参考](docs/CONFIGURATION.md)**。

---

## 数据存放与安全说明

- **数据隔离存放**：独立发行版将配置、登录会话、状态账本与历史记录存放在系统用户目录，升级替换程序不会覆盖个人数据（源码模式默认存放在项目目录，均可通过 `--home` 自定义）：
  - **Windows**：`%LOCALAPPDATA%\TelegramCheckin`
  - **Linux**：`~/.local/share/telegram-checkin`
  - **macOS**：`~/Library/Application Support/TelegramCheckin`
- **远程访问保护**：默认仅监听本机 `127.0.0.1:8577`；如需局域网或公网访问，系统会强制要求配置访问令牌，防止未授权操作。
- **关于群聊发言授权**：每日自动签到、只读补查、草稿保护与微信推送**永久开放且不受任何限制**；仅「群聊自动发言」功能需要对应账号的离线授权码激活。

> [!IMPORTANT]
> 数据目录与导出的迁移包包含账号登录态、配置和通知密钥，请妥善保管，切勿上传至任何公开仓库或分享给他人。

---

## 常见问题

<details>
<summary><strong>「已确认」「待核对」「失败」分别代表什么？待核对要重发吗？</strong></summary>

- **已确认**：已收到明确归属于本账号的成功回复、按钮弹窗或同共用系统代签完成，今日不会再重发。
- **待核对**：消息已发出，但暂未捕获到可归属的明确反馈。**建议先点「补查反馈」做只读核验**，确认未到账再考虑单群重签。
- **失败**：执行过程中出现导航、禁言、权限或网络错误；系统会区分是否已经发出，未发出的可放心补试。

</details>

<details>
<summary><strong>需要配置代理或 VPN 吗？</strong></summary>

需要确保运行机器可以访问 Telegram 网页版。程序会自动探测系统代理和常见本地代理端口，也支持在网页内手动填写全局或单账号代理并一键测试连通性。如果本机代理环境下预检误报，可在全局设置勾选「跳过执行前网络代理预检」。

</details>

<details>
<summary><strong>群聊输入框里没发出去的草稿会被覆盖吗？</strong></summary>

不会。每次签到或发言前程序都会备份并暂清原有草稿，结束后无论是成功、失败还是手动取消，都会按原账号、原会话与原话题恢复并交由 Telegram 云端保存。遇到异常无法确认恢复时，会保留本地备份并在界面醒目提示。

</details>

<details>
<summary><strong>如何升级到新版本？会丢登录状态和配置吗？</strong></summary>

不会丢失。可以在「定时与通知」页面直接点击检查并一键更新（自动校验完整性、平滑重启，失败会自动回滚），或者关闭程序后直接解压覆盖新版程序目录。

</details>

<details>
<summary><strong>手机打开 <code>/m</code> 提示无法连接怎么办？</strong></summary>

1. 程序默认仅允许本机访问。请在桌面端顶栏点击「**手机遥控**」，使用内置按钮一键开启局域网访问并自动生成访问令牌。
2. 云服务器请确认防火墙与云安全组已放行 `8577` 端口，并在「手机遥控」弹窗内点击探测公网 IP 保存为默认地址；若手机开启了代理软件，请将服务器地址加入直连/绕过列表。

</details>

<details>
<summary><strong>可以在多台设备上同时运行同一账号的自动签到吗？</strong></summary>

不建议。多台设备同时开启同一账号的定时签到容易引发会话互挤或重复发送；迁移到云服务器后，请关闭旧设备上的定时任务。

</details>

---

## 相关文档与许可协议

**[配置与判定参考](docs/CONFIGURATION.md)** · **[云服务器部署指南](docs/CLOUD.md)** · **[版本更新记录](CHANGELOG.md)** · **[CC BY-NC 4.0 许可协议](LICENSE)**

本项目采用 [Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](LICENSE) 协议开源（署名-非商业性使用，禁止商业用途）。本项目为独立开源工具，与 Telegram 官方无任何隶属关系。
