<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin 图标">

  <h1>Telegram Checkin</h1>

  <p>
    <strong>简体中文</strong> · <a href="README_EN.md">English</a>
  </p>

  <p><strong>面向个人多账号的 Telegram Web 自动化签到与发言工作台</strong></p>
  <p>无需申请 <code>api_id</code> / <code>api_hash</code>，一次扫码持久登录，支持桌面端与低配 Windows / Linux 云服务器 7×24 无人值守运行。</p>

  <p>
    <a href="#下载"><strong>下载 v1.14.2</strong></a> ·
    <a href="#核心功能">核心功能</a> ·
    <a href="#界面预览">界面预览</a> ·
    <a href="#快速开始">快速开始</a> ·
    <a href="#云服务器部署">云端部署</a> ·
    <a href="#常见问题">常见问题</a> ·
    <a href="#命令行参考">命令行参考</a> ·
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

  <p><sub>图示均为匿名示例数据 · 内置 Apple Liquid Glass 液态玻璃日间与夜间双主题</sub></p>
</div>

---

## 核心功能

| 场景 | Telegram Checkin 的解决方式 |
| --- | --- |
| **免 API 凭据，覆盖全类型会话** | 基于真实浏览器操作 Telegram Web K，扫码一次即可持久保持登录；支持普通群组、只读频道、私聊机器人与**论坛话题（Forum Topics）**自动识别定位，并支持账号/群组独立启停与账号级独立代理。 |
| **六种签到方式与共用系统** | 支持文字、口令、仅按钮、口令＋多级按钮、图片＋文字、仅图片及多步顺序动作；支持多行随机文案、数字通配判定词，以及**共用签到系统**（主群确认成功即全组共享完成，免重复触发）。 |
| **可信证据归属与防重发机制** | 结合消息 ID 与发送时间边界，关联捕获机器人回复、弹窗、Toast 与按钮更新，清晰区分**已确认 / 待核对 / 失败**；当日已发或状态不明的目标默认只读补查，绝不盲目重发。 |
| **云端草稿无损保护** | 进入会话前自动备份并清空原输入框草稿，无论签到成功、失败或中途取消均原样恢复，交由 Telegram 云端保存；无法可靠恢复时保留本地备份并醒目提示。 |
| **无人值守闭环与微信推送** | 内置自定义时区每日定时调度与 Server酱微信结果汇总，自动串起**发言避让 → 主轮签到 → 未发瞬时故障补试 → 待核对延迟只读补查 → 推送汇总 → 恢复发言与联动**。 |
| **双端 Liquid Glass 与手机遥控** | 桌面端 `/` 与手机端 `/m` 共享 Liquid Glass 四级空间层次与日夜三段光学材质真源（搭载高分辨率双 SVG 微色散折射透镜、按压穹顶微膨胀交互反馈、动态倾角 1px 菲涅尔棱线高光、弹性微馈与平滑镜面追踪，含降级/减动效保护）；顶栏内置纯前端 SVG 二维码（支持云服务器公网 IP 探测保存、`gui_host` 校验与本地管理接口 CSRF/Host/代理脱敏防护，以及任务运行中延迟生效与 `#token=` 免输接入），`/m` 支持防误触二次确认弹窗、完整错误与草稿告警详情、发言日志局部无闪烁刷新、2FA 轮询纪元防护与跨轮询草稿保留。 |
| **多账号并发发言与滑窗限速** | 支持多账号独立并发发言，**内置基于 Ed25519 绑定真实账号 UID 的自动发言授权门禁与多层级防错护栏**（自动离线只读 Chromium LevelDB 提取已登录账号 UID 免重启匹配生效；仅授权限于自动发言任务，每日签到、只读补查、草稿恢复与通知推送永久不受限），提供**方案级「每分钟（60 秒）内发言数量上限」持久滑窗限速**与**「最晚停止时间（`stop_time`）」**，支持暂停内微调、热切大 `.txt` 语料库及网络/慢速/防漏记账自愈与熔断保护。 |

```mermaid
flowchart LR
    A["1. 准点触发与发言避让"] --> B["2. 多账号受控并发签到"]
    B --> C["3. 未发瞬时故障自动补试"]
    C --> D["4. 待核对项延迟只读补查"]
    D --> E["5. 微信结果汇总推送"]
    E --> F["6. 恢复发言与准点联动"]
```

---

## 界面预览

### 定时与云端全链路配置

<img src="docs/assets/automation.png" width="880" alt="定时与云端全链路配置界面">

<details>
<summary>展开查看：论坛话题选择弹窗</summary>

<br>

<img src="docs/assets/topic-picker.png" width="880" alt="论坛话题选择弹窗">

</details>

---

## 下载

当前稳定版本：**v1.14.2**（独立发行包已内置运行环境，无需单独安装 Python；浏览器内核在首次使用时按命令下载）。

| 平台与架构 | 独立发行包 | SHA-256 校验 |
| --- | --- | --- |
| **Windows x64** | [`telegram-checkin-v1.14.2-windows-x64.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-windows-x64.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-windows-x64.zip.sha256) |
| **Linux x64** | [`telegram-checkin-v1.14.2-linux-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-x64.tar.gz.sha256) |
| **Linux ARM64** | [`telegram-checkin-v1.14.2-linux-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-arm64.tar.gz.sha256) |
| **macOS Apple Silicon** | [`telegram-checkin-v1.14.2-macos-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-arm64.tar.gz.sha256) |
| **macOS Intel** | [`telegram-checkin-v1.14.2-macos-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-x64.tar.gz.sha256) |

[完整发行源码包](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2.zip)（[`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2.zip.sha256)） · [最新发行页](https://github.com/ElmaTony/telegram-checkin/releases/latest) · [全部历史版本](https://github.com/ElmaTony/telegram-checkin/releases)

<details>
<summary>如何校验下载包的 SHA-256 摘要</summary>

```powershell
# Windows (PowerShell)
Get-FileHash .\telegram-checkin-v1.14.2-windows-x64.zip -Algorithm SHA256
```

```bash
# Linux
sha256sum -c telegram-checkin-v1.14.2-linux-x64.tar.gz.sha256

# macOS
shasum -a 256 -c telegram-checkin-v1.14.2-macos-arm64.tar.gz.sha256
```

</details>

> [!NOTE]
> 运行主机需能访问 Telegram Web。Linux 如缺少浏览器系统依赖，请先执行 `sudo ./telegram-checkin --install-browser-deps`；macOS 独立包暂未经过 Apple 公证，首次运行请在系统「隐私与安全性」设置中放行。

---

## 快速开始

### 1. 安装浏览器内核并启动工作台

解压下载的对应平台压缩包并保持目录结构完整，首次运行先安装浏览器内核：

```powershell
# Windows (PowerShell) —— 单内核精简安装
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

```bash
# macOS / Linux（无图形桌面的 Linux 服务器可追加 --only-shell 节省空间）
./telegram-checkin --install-browser
./telegram-checkin
```

启动后在浏览器打开 **[http://127.0.0.1:8577](http://127.0.0.1:8577)**；手机浏览器可访问同地址下的 **`/m`** 或点击桌面顶栏「手机遥控」扫码接入。

<details>
<summary>从源码运行（Python 3.11+）</summary>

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
# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python app.py --install-browser
.venv/bin/python app.py
```

</details>

### 2. 四步完成首次配置

1. **添加账号并登录**：在「账号与规则」新增账号并保存；支持桌面窗口扫码、无头服务器网页端远程扫码 + 两步验证（2FA），或导入迁移包免扫码登录。
2. **选择会话与规则**：从 Telegram 会话列表勾选目标群组、频道或机器人（论坛群自动列出话题），按需配置签到动作与专属判定词。
3. **试跑并核验结果**：在「签到工作台」发起全部待办、单账号或跨账号多选批量执行／只读补查，在右侧详情栏查看机器人回复与消息 ID 证据。
4. **开启定时与通知**：在「定时与通知」设置每日执行时间与时区（低配云服务器可点**一键套用低配云端推荐配置**），按需配置 Server酱 `SendKey` 并发送测试通知。

---

## 云服务器部署

支持将桌面端已登录的多账号会话离线迁移至 **Windows** 或 **Linux** 云服务器（1–2 GB 低配主机友好），免重新扫码并保留当日防重发记录：

### 1. 在本机导出轻量迁移包

```powershell
# 仅导出账号登录态与签到规则（不含发言语料与历史 CSV，通常仅数十 KB）
.\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history

# 或生成 Windows 云服务器开箱即用包（含程序、离线会话、自适配与开机自启脚本）
.\telegram-checkin.exe --pack-cloud-ready TelegramCheckin-Cloud-Ready.zip --app-dir .\ --no-messager
```

### 2. Windows 云服务器上线

- **开箱即用包**：解压至英文目录（如 `C:\TelegramCheckin`）后双击 `Start-GUI.bat`（自动适配低配并发、轻量内核与本机代理探测）；无桌面后台常驻可运行 `Run-Headless-Service.bat`，右键管理员运行 `Install-AutoStart-Task.bat` 注册系统开机自动启动。
- **独立发行包**：解压官方 `windows-x64.zip` 后，在网页端直接上传导入 `cloud-bundle.zip`，或运行 `.\telegram-checkin.exe --import-data cloud-bundle.zip`。

### 3. Linux 云服务器一键安装（Ubuntu 22.04 / 24.04）

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
# 自动安装无头浏览器、导入迁移包、体检环境并注册 systemd（1–2G 内存推荐附加 --swap 2048）
sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
```

日常通过 SSH 本地端口转发安全访问远程工作台：`ssh -L 8577:127.0.0.1:8577 user@server`（如需对外监听，须配置访问令牌 `CHECKIN_GUI_TOKEN`）。完整运维与故障排查请参阅 **[云服务器部署指南](docs/CLOUD.md)**。

---

## 常见问题

<details>
<summary><strong>结果中的「已确认」「待核对」「失败」有什么区别？待核对能直接重发吗？</strong></summary>

- **已确认**：已捕获明确归属本账号的成功回复、弹窗或按钮更新（或同共用系统已代签完成）。
- **待核对**：消息已发出，但暂未收到可归属本账号的明确结果。**请先点击「补查反馈」做只读核验**，不要盲目重发。
- **失败**：执行过程出现导航、权限或交互错误；系统会清晰区分「未发送失败」与「发送后失败」，不会误重发已发出的会话。

</details>

<details>
<summary><strong>需要配置代理或 VPN 吗？云端开启代理后仍提示连不上怎么办？</strong></summary>

运行主机需要能够访问 Telegram Web。程序会自动探测系统代理、环境变量与常见本地代理端口，也支持在「账号与规则」中配置全局或账号级独立代理，并提供一键测通 Telegram / GitHub 工具。若确需绕过任务前代理连通性预检，可在全局设置中勾选**跳过执行前网络代理预检**直接交由浏览器连接。

</details>

<details>
<summary><strong>群聊输入框里原本没发出的草稿会被覆盖吗？</strong></summary>

不会。进入会话执行前程序会自动备份并清空现有草稿，执行结束后无论成功、失败或中途取消，都会按原账号、原群与原话题恢复草稿，交由 Telegram 云端保存。若因界面状态变化无法可靠恢复，本地备份会完整保留并在工作台醒目提醒。

</details>

<details>
<summary><strong>如何升级到新版本？会覆盖我的账号登录态和配置吗？</strong></summary>

不会覆盖。可在「定时与通知」面板点击一键检查并自动更新（校验 `.sha256` 完整性后替换并自动重启），也可以退出程序后直接用新版压缩包替换程序目录。独立发行包的用户数据与登录态均保存在独立的系统数据目录中，升级过程不会触碰。

</details>

<details>
<summary><strong>手机浏览器打开 `/m` 提示 `net::ERR_CONNECTION_REFUSED` 怎么办？</strong></summary>

1. **未开启局域网/外部监听**：默认仅监听 `127.0.0.1:8577`。点击桌面顶栏「**手机遥控**」→ 若提示仅监听本机，直接在弹窗内点**「一键开启局域网访问并重启」**（自动切换为 `0.0.0.0` 并生成记住访问令牌 `gui_token`，任务运行期间也会先落盘保存并在空闲或重启后生效；Linux systemd 若由 `CHECKIN_GUI_HOST` 环境变量锁定，按弹窗提示修改 `/etc/telegram-checkin.env` 并重启服务）。
2. **云服务器公网 IP 与防火墙 / 代理**：云主机网卡通常仅展示 `10.x` / `172.x` VPC 内网 IP，外网手机扫码可在「手机遥控」弹窗点击**「探测公网 IP」**并**「保存为默认地址」**（持久化为 `gui_public_url`），同时确认系统防火墙与云控制台安全组已放行 `8577/tcp`；若服务器开启代理客户端建议使用「系统代理」而非 TUN 全局劫持入站回包，手机端如有代理请关闭或绕过目标 IP。

</details>

<details>
<summary><strong>为什么自动发言需要授权，会影响每日签到吗？</strong></summary>

完全不影响。授权机制采用绑定真实 Telegram 数字 UID 的离线 Ed25519 签名验证，**仅限制自动群聊发言任务的启动与发送**，每日自动签到、只读状态补查、草稿备份恢复、通知推送以及面板基础设置均完全解耦且永久不受任何限制。已登录账号会自动从本地浏览器 LevelDB 会话离线识别真实 UID，在面板授权管理卡片粘贴导入 `TCML1...` 授权码即可立即生效，支持无外网环境离线验签。

</details>

<details>
<summary><strong>可以在多台设备上同时运行同一个账号的自动签到吗？</strong></summary>

不建议且请避免这样做。同一账号在多台主机同时开启每日自动调度，容易造成会话互相挤占或重复发送。迁移到云服务器后，请关闭旧电脑上的自动定时计划。

</details>

---

## 命令行参考

| 参数 | 说明 |
| --- | --- |
| *(无参数)* / `--gui` | 启动 Web 工作台与内置定时服务（默认监听 `127.0.0.1:8577`） |
| `--schedule` | 纯命令行后台常驻定时服务（与 `--gui` 二选一，勿同时运行） |
| `--run` | 立即执行一轮签到后退出（可加 `--account <账号名>` 指定单账号） |
| `--recheck` | 只读补查今日待核对会话，绝不重新发送（支持 `--account`） |
| `--probe` | 只读体检账号登录态、目标会话与话题可达性（不发任何消息） |
| `--status` | 秒级离线输出版本、登录态、今日统计与定时状态的 JSON 快照 |
| `--doctor --browser --network` | 全面体检环境、权限、时区、无头浏览器与 Telegram 连通延迟 |
| `--install-browser` | 安装 Chromium 内核（无桌面 Linux 推荐 `--only-shell`，桌面单内核推荐 `--no-shell`） |
| `--export-data <路径>` | 离线导出云端迁移包（支持 `--no-messager`、`--no-history` 瘦身） |
| `--import-data <路径>` | 校验完整性并导入迁移包，自动适配当前主机环境与低内存并发 |
| `--inspect-bundle <路径>` | 只读校验迁移包完整性并预览包含的账号与会话摘要 |
| `--adapt-cloud` | 自动检测并适配当前主机的代理、浏览器渠道、轻量模式与并发上限 |
| `--pack-cloud-ready <路径>` | 生成 Windows 云服务器开箱即用部署包（可选 `--with-browser` 内嵌内核） |
| `--check-update` / `--update` | 检查并安全下载校验 GitHub 最新正式版完成升级 |
| `--notify-test` | 按当前已保存结果发送一次 Server酱推送样式预览（不触发签到） |
| `--home <目录>` | 指定自定义数据存储目录（等效于环境变量 `CHECKIN_HOME`） |

---

## 数据目录与安全说明

源码模式默认将数据保存在项目根目录；独立发行包将数据隔离保存在系统用户目录（支持通过 `--home` 或 `CHECKIN_HOME` 覆盖）：

- **Windows**：`%LOCALAPPDATA%\TelegramCheckin`
- **Linux**：`~/.local/share/telegram-checkin`（遵循 `XDG_DATA_HOME`）
- **macOS**：`~/Library/Application Support/TelegramCheckin`

> [!IMPORTANT]
> 数据目录与导出的云端迁移包内含 `config.yaml`、Telegram 浏览器登录会话、`data/secrets.json`（SendKey）与签到记录，属于高度敏感凭据，请妥善保管且切勿上传至任何公开仓库。私有发言语料（`data/local-corpus.json`）仅限本机使用，永不随源码或迁移包外传。

---

## 相关文档与许可证

**[配置与判定参考](docs/CONFIGURATION.md)** · **[云服务器部署指南](docs/CLOUD.md)** · **[版本更新记录](CHANGELOG.md)** · **[CC BY-NC 4.0 License](LICENSE)**

本项目自 v1.11.0 起基于 [CC BY-NC 4.0 协议](LICENSE)（署名-非商业性使用 4.0 国际）开源发布，严禁用于任何商业用途，为独立开源工具，与 Telegram 官方无隶属关系。
