<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin 图标">

  <h1>Telegram Checkin</h1>

  <p>
    <strong>简体中文</strong> · <a href="README_EN.md">English</a>
  </p>

  <p><strong>面向个人多账号的 Telegram Web 自动化签到与群聊发言技术工作台</strong></p>
  <p>无需申请 <code>api_id</code> / <code>api_hash</code>，扫码一次持久保持登录，支持桌面端、手机端 <code>/m</code> 遥控及低配 Windows / Linux 云服务器 7×24 无人值守运行。</p>

  <p>
    <a href="#下载与校验"><strong>下载 v1.16.0</strong></a> ·
    <a href="#架构总览">架构总览</a> ·
    <a href="#核心功能手册">核心功能</a> ·
    <a href="#界面预览">界面预览</a> ·
    <a href="#安装与快速上手">快速上手</a> ·
    <a href="#云服务器部署与离线迁移">云端部署</a> ·
    <a href="#安全架构与数据隔离">安全与数据</a> ·
    <a href="#命令行参考">命令行参考</a> ·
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

  <p><sub>图示均为匿名示例数据 · 内置 Apple Liquid Glass 日间与夜间双主题</sub></p>
</div>

---

## 架构总览

Telegram Checkin 通过 Playwright 驱动独立 Chromium 会话操作 **Telegram Web K（`web.telegram.org/k/`）**，免去申请官方 API 密钥的门槛，同时在本地构建了完整的防重发账本、云端草稿保护与无人值守调度控制面。

| 架构层次 | 核心职责与实现机制 |
| --- | --- |
| **双端交互控制面（`/` 与 `/m`）** | 桌面工作台 `/` 与移动端遥控界面 `/m` 共享 Apple Liquid Glass 四级光学材质与日/夜/跟随系统三段主题；支持离线 SVG 二维码接入、无头网页扫码 + 两步验证（2FA）、实时运行日志与暂停内联微调。 |
| **自动化调度与编排层** | 支持自定义 IANA 时区每日定时签到、多账号受控并发（`messager_max_concurrency`）、Server酱微信推送、自动检查/校验/原子升级，以及签到与群聊发言的跨任务锁协调。 |
| **Web K 浏览器引擎与核验层** | 每次动作严格核对可见会话标题、Peer ID 与论坛话题 ID；基于消息 ID 与发送时间边界通过非破坏式 `MutationObserver` 精准归属反馈，内置零发送前打字完整性校验、短慢速冷却自适应、浏览器崩溃自愈重建及云端草稿无损备份恢复。 |
| **安全边界与数据隔离层** | 采用 OS 级非阻塞文件锁防多实例冲突、原子写盘防损坏；独立包数据完全隔离于系统用户目录，非回环监听强制访问令牌，并针对自动发言内置 Ed25519 离线签名 + 异步吊销清单门禁（与签到完全解耦）。 |

```mermaid
flowchart LR
    A["1. 准点触发与发言避让"] --> B["2. 多账号受控并发签到"]
    B --> C["3. 零发送瞬时故障补试"]
    C --> D["4. 待核对项延迟只读补查"]
    D --> E["5. 微信结果汇总推送"]
    E --> F["6. 恢复发言与准点联动"]
```

---

## 核心功能手册

### 1. 免 API 多账号与全类型会话管理

- **一次扫码持久会话**：基于真实浏览器独立 Profile 目录保存登录态，支持桌面窗口扫码、无头云服务器网页端远程扫码（含 Cloud Password 两步验证），以及跨平台离线迁移免重扫。
- **全类型目标覆盖**：支持普通群组、只读公告频道、私聊机器人与**论坛话题群（Forum Topics）**；论坛群自动读取话题列表并同时绑定完整名称与精确 `topic_id`，防止同名话题错发。
- **精细化账号与网络控制**：支持账号与会话独立启停（`enabled`）、账号排序、单群等待时间覆盖（`reply_wait_seconds`）、跨账号复制规则、账号级独立代理（`web_proxy`）与规则校验导入导出。

### 2. 六种签到方式、多步动作链与共用系统

支持按顺序组合多个动作（单步或多步独立判定），完整覆盖主流签到机器人的交互形态：

| 签到方式 | 适用场景与核心能力 |
| --- | --- |
| **文字签到** | 发送自定义文字，支持多行随机抽取一条。 |
| **口令签到** | 发送 `/checkin` 等斜杠命令，自动规避自动补全吞回车。 |
| **口令＋按钮** | 发送口令后按行依次点击多级 Inline 按钮，联合监测弹窗、Toast 与按钮更新。 |
| **仅按钮** | 直接点击机器人消息按钮（兼容无输入框的公告频道或禁言群），支持私聊自动匹配最新按钮。 |
| **图片＋文字** | 支持本地单图或多图随机上传并附带文字说明，内置鉴权预览与路径跨平台归一化。 |
| **仅图片** | 仅上传图片完成打卡，导出迁移包时自动按 SHA-256 去重打包。 |

- **共用签到系统（`share_group`）**：同账号内将多个同后端系统的群设为同一共用组并可指定主群；任一成员确认成功后，其余成员自动标记共享完成并跳过发送，避免重复触发。
- **灵活判定词与测试沙盒**：支持全局及单群专属成功/失败词，内置数字通配符（`X` / `{n}`），并提供不触网、不发信的判定词沙盒即时调试。

### 3. 可信证据归属、防重发与只读补查

系统以**服务器正式消息 ID + 发送时间边界**建立严格的结果归属，杜绝把群内其他成员的「签到成功」误判为本人成功：

| 状态 | 含义 | 推荐操作与防重发策略 |
| --- | --- | --- |
| **已确认** | 捕获到明确回复本轮消息、唯一提及本账号数字 ID 或私聊对手方回执（或同共用系统代签完成）。 | 今日常规轮次与批量待办自动跳过，避免重复发信。 |
| **待核对** | 消息已发出或按钮已点击，但暂未收到可确认归属的明确反馈。 | **优先执行「只读补查」**（按发送时间回溯历史且绝不重发）；支持工作台勾选批量补查与 CLI `--recheck`。 |
| **失败** | 导航、权限、禁言、账号冻结或必要按钮缺失导致的执行错误。 | 严格区分「未发送失败」与「发送后失败」：前者允许自动或手动补试，后者防重发提醒先核对再决定。 |

### 4. 云端草稿无损保护

进入任意会话执行签到或发言前，引擎自动备份输入框原草稿（含多行文本与 Emoji 还原）至本地 `checkin-drafts/` 并清空输入框；执行完成后——无论成功、失败或中途取消——均按**原账号、原会话、原话题**原样恢复草稿并交由 Telegram 云端保存。若检测到会话变化、用户新输入或其他无法可靠恢复的情形，系统保留本地备份并在工作台详情与通知中醒目提醒，绝不覆盖新内容。

### 5. 无人值守调度、微信推送与多账号并发发言

- **6 步无人值守闭环**：支持任意 IANA 时区每日定时调度与开机补跑（`catch_up`），自动衔接发言让锁、并发签到、仅限零发送瞬时故障的冷却补试、待核对项延迟只读补查、Server酱微信结果汇总（支持「仅异常时推送」）以及发言恢复与准点联动。
- **多账号并发群聊定量发言**：
  - **精细节奏与滑窗限速**：配置总量、每批连发数、句间间隔（`≥ 3s`）、批间休息，以及持久化落盘的**方案级每分钟限速（`max_per_minute`，60 秒滑动窗口 `1–60` 条/分）**，跨暂停、重启与续发严格遵守上限。
  - **灵活预约与截止控制**：支持单次（`once`）、每日（`daily`）与每周周几（`weekly`）整套方案启动窗预约（可选窗内随机起跑）、多子时段定量配额与最低条数条件（`min_count`），以及全链路统一的**方案级最晚停止时间（`stop_time`，支持跨零点）**。
  - **大语料库、暂停微调与防风控自愈**：支持多份大型 `.txt` 语料库管理与一键切换（单文件最高 100,000 行，手动池上限 50,000 条；公开源码零预置语料）；任务暂停时可在状态卡内联微调剩余条数、间隔、限速、停止时间、自动撤回并热切换语料；支持发送后精准核对本人 ID 与原文的定时自动撤回（`5–86400s`），自动等待慢速模式并在遇 `FROZEN` / `PEER_FLOOD` / 长时限流或禁言时即时熔断，对可恢复网络抖动与中断支持自动退避续发。

### 6. 双端 Apple Liquid Glass 界面与 `/m` 手机遥控

- **共享光学设计系统**：桌面端 `/` 与移动端 `/m` 共用 Apple Liquid Glass 2.0 四级空间层次与日/夜/跟随系统三段玻璃材质令牌，搭载无色偏 RGB 光学折射滤镜（`feComposite` 精确通道合成）、背景层合成动态镜面追光、横向跟手拖拽水透镜（支持 `/m` 底部 TabBar、分段筛选器、主题开关与桌面筛选条）、阻尼弹簧微馈与运行态流动光带，完整支持 `prefers-reduced-motion` 与无 `backdrop-filter` 降级。
- **免安装手机遥控 `/m`**：桌面顶栏内置离线 SVG 二维码弹窗，支持自动过滤 TUN 虚拟网卡识别局域网地址、一键开启 `0.0.0.0` 监听并自动生成记住访问令牌（任务运行中可延迟生效）、云服务器直连探测并持久化默认公网地址（`gui_public_url`），以及 `#token=` 一次性免输接入。`/m` 覆盖总览、防误触二次确认签到与补查、远程扫码 2FA、多账号发言实时控制/微调与系统日志运维。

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

## 下载与校验

当前稳定版本：**v1.16.0**。各平台独立发行包已内置完整 Python 运行环境，解压即用，仅需在首次启动前按命令下载 Chromium 浏览器内核。

| 平台与架构 | 独立发行包 | SHA-256 校验 |
| --- | --- | --- |
| **Windows x64** | [`telegram-checkin-v1.16.0-windows-x64.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-windows-x64.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-windows-x64.zip.sha256) |
| **Linux x64** | [`telegram-checkin-v1.16.0-linux-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-x64.tar.gz.sha256) |
| **Linux ARM64** | [`telegram-checkin-v1.16.0-linux-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-arm64.tar.gz.sha256) |
| **macOS Apple Silicon** | [`telegram-checkin-v1.16.0-macos-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-arm64.tar.gz.sha256) |
| **macOS Intel** | [`telegram-checkin-v1.16.0-macos-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-x64.tar.gz.sha256) |

[下载 v1.16.0 完整发行源码包](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0.zip)（[`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0.zip.sha256)） · [最新发行页](https://github.com/ElmaTony/telegram-checkin/releases/latest) · [全部历史版本](https://github.com/ElmaTony/telegram-checkin/releases)

<details>
<summary>如何校验下载包的 SHA-256 摘要</summary>

```powershell
# Windows (PowerShell)
Get-FileHash .\telegram-checkin-v1.16.0-windows-x64.zip -Algorithm SHA256
```

```bash
# Linux
sha256sum -c telegram-checkin-v1.16.0-linux-x64.tar.gz.sha256

# macOS
shasum -a 256 -c telegram-checkin-v1.16.0-macos-arm64.tar.gz.sha256
```

</details>

> [!NOTE]
> 运行主机需具备访问 Telegram Web 的网络或代理条件。Linux 若缺少系统级 Chromium 依赖，请先执行 `sudo ./telegram-checkin --install-browser-deps`；macOS 独立包暂未经过 Apple 公证，首次打开请在「系统设置 → 隐私与安全性」中放行。

---

## 安装与快速上手

### 1. 安装浏览器内核并启动

解压对应平台的发行包并保持目录完整，首次运行安装 Chromium 内核：

```powershell
# Windows (PowerShell) —— 推荐单内核精简安装，避免重复下载无头壳
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

```bash
# macOS / Linux（无图形桌面的 Linux 云主机推荐追加 --only-shell 节省空间）
./telegram-checkin --install-browser
./telegram-checkin
```

启动后在浏览器访问 **[http://127.0.0.1:8577](http://127.0.0.1:8577)**；手机浏览器可访问同地址下的 **`/m`** 或通过顶栏「手机遥控」二维码接入。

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

1. **添加账号并完成登录**：在「账号与规则」新增账号并保存，通过本地浏览器扫码、无头服务器网页扫码（支持 2FA），或导入云端迁移包免扫码恢复登录态。
2. **勾选目标会话与签到规则**：从会话列表选取目标群组、频道或机器人（论坛群自动列出话题），配置签到动作链、共用系统与可选专属判定词。
3. **试跑与证据核验**：在「签到工作台」发起全部待办、单账号或跨账号多选批量执行／只读补查，在右侧详情栏检查回复原文、消息 ID 与草稿状态。
4. **开启定时调度与通知**：在「定时与通知」设定每日执行时间与时区（1–2 GB 低配主机可点**一键套用低配云端推荐配置**），按需配置 Server酱 `SendKey` 并测试推送。

---

## 云服务器部署与离线迁移

支持将本机已登录的多账号会话离线迁移至 **Windows** 或 **Linux** 云主机（针对 1–2 GB 内存实例优化），免重新扫码并完整延续当日防重发账本。

### 1. 在本机导出精简迁移包

```powershell
# 仅导出离线登录态、签到规则与密钥（排除发言语料与历史 CSV，通常仅数十 KB）
.\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history

# 只读校验迁移包完整性并预览包含的账号摘要
.\telegram-checkin.exe --inspect-bundle cloud-bundle.zip

# 或生成 Windows 云服务器开箱即用包（含独立程序、离线会话、自适配与开机自启脚本）
.\telegram-checkin.exe --pack-cloud-ready TelegramCheckin-Cloud-Ready.zip --app-dir .\ --no-messager
```

### 2. Windows 云服务器上线

- **开箱即用包**：解压至英文目录（如 `C:\TelegramCheckin`）后双击 `Start-GUI.bat`（自动清除未监听的旧本机回环代理、按物理内存收敛并发并启用省资源内核模式）；无桌面后台常驻可运行 `Run-Headless-Service.bat`，右键管理员运行 `Install-AutoStart-Task.bat` 注册无 72 小时限制的系统开机自启任务。
- **官方独立包**：解压 `windows-x64.zip` 后，在网页端直接上传导入 `cloud-bundle.zip`，或运行 `.\telegram-checkin.exe --import-data cloud-bundle.zip`。

### 3. Linux 云服务器一键部署（Ubuntu 22.04 / 24.04）

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
# 自动安装轻量无头内核 (--only-shell)、导入迁移包、环境自检并注册 systemd（低内存推荐附加 --swap 2048）
sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
```

推荐日常通过 SSH 本地端口转发访问控制台：`ssh -L 8577:127.0.0.1:8577 user@server`。完整运维、代理与排障指南请参阅 **[云服务器部署指南](docs/CLOUD.md)** 与 **[配置与判定参考](docs/CONFIGURATION.md)**。

---

## 安全架构与数据隔离

### 控制台网络与鉴权防护

- **默认仅回环监听**：控制台默认绑定 `127.0.0.1:8577`，任何非回环地址（如 `0.0.0.0` 或 `::`）均强制要求配置 `gui_token` 或环境变量 `CHECKIN_GUI_TOKEN` 才允许启动。
- **全链路请求防护**：所有 API、文件上传/预览与下载均须携带 `X-Token` 与 `X-Requested-With`；内置跨站 `Origin` / `Sec-Fetch-Site: cross-site` CSRF 拦截、回环模式 `Host` 白名单、非对称安全权限（密钥文件 `0o600`）及全链路代理凭据脱敏。

### 自动发言 Ed25519 混合授权门禁

- **签到与发言完全解耦**：每日自动签到、只读补查、只读体检、草稿无损保护与微信推送**永久开放且不受授权限制**；授权门禁仅作用于自动群聊发言任务的启动、预约与续发。
- **离线验签与双门禁机制**：采用零依赖 RFC 8032 Ed25519 离线签名（`TCML1` 授权码绑定真实 Telegram 数字 UID）配合后台低频 ETag 签名吊销清单与单调时钟校准；内置纯 Python 只读 Chromium LevelDB 解析器，可自动离线提取已登录账号真实 UID 并即时激活，同时在发前实时复核真实账号防止顶替篡改。

### 数据目录与核心持久文件

源码模式默认将数据存放在项目根目录；独立发行包将数据隔离保存在 OS 用户目录（均可通过 `--home` 或 `CHECKIN_HOME` 覆盖）：

- **Windows**：`%LOCALAPPDATA%\TelegramCheckin`
- **Linux**：`~/.local/share/telegram-checkin`（遵循 `XDG_DATA_HOME`）
- **macOS**：`~/Library/Application Support/TelegramCheckin`

| 路径 | 用途与安全说明 |
| --- | --- |
| `config.yaml` / `.bak` | 账号、会话规则、代理、定时与全局配置（修改前自动备份） |
| `data/web_profiles/` | 各账号独立 Chromium 登录会话、草稿备份与 `.uid.json` 缓存 |
| `state.json` / `.bak` | 当日签到标记、完整结果与可补查的消息证据账本 |
| `data/secrets.json` | Server酱 `SendKey` 私密密钥（永不回显、不进日志） |
| `data/messager.json` / `messager-state.json` | 群聊发言方案配置、运行断点、滑窗限速与待撤回队列 |
| `data/corpus_txt/` | 上传的多份大型 `.txt` 发言语料库（支持云端迁移同步） |
| `data/local-corpus.json` | 可选本机私有分类语料库（仅存本机，永不随源码或迁移包外传） |
| `data/messager-license.json` | 已导入的自动发言 `TCML1` 离线授权码与备份 |
| `history/YYYY-MM.csv` & `logs/` | 打卡记录 CSV、滚动运行日志（5 MB × 3）与抓取审计记录 |

> [!IMPORTANT]
> 数据目录与导出的云端迁移包包含账号浏览器登录态、`config.yaml` 与 `SendKey`，属于高度敏感凭据，请妥善保管并严禁上传至任何公开仓库。

---

## 命令行参考

可执行文件在源码模式下为 `python app.py`，在独立发行包中为 `./telegram-checkin`（Windows 为 `.\telegram-checkin.exe`）。

### 运行、调度与只读巡检

| 参数 | 说明 |
| --- | --- |
| *(无参数)* / `--gui` | 启动 Web 工作台与内置定时服务（默认监听 `127.0.0.1:8577`） |
| `--schedule` | 纯命令行后台常驻定时服务（与 `--gui` 二选一，切勿同时运行） |
| `--run` | 立即执行一轮签到后退出（可配合 `--account <账号名>` 指定单账号） |
| `--recheck` | 只读补查今日待核对会话，绝不重新发送（支持 `--account`） |
| `--probe` | 只读体检账号登录态、目标会话与话题可达性（不发送任何消息） |
| `--login <账号名>` | 为已保存账号打开桌面浏览器窗口进行扫码登录 |
| `--status` | 秒级离线输出版本、登录态、今日统计、调度与授权状态的 JSON 快照 |
| `--doctor [--browser] [--network]` | 体检运行环境、权限、时区数据库、无头浏览器启动与 Telegram 连通延迟 |
| `--notify-test` | 按当前已保存结果发送一次 Server酱微信推送预览（不触发签到） |
| `--selftest` | 运行内置纯逻辑自检（不连接网络与浏览器） |
| `--home <目录>` / `--version` | 指定自定义数据存储目录（等效 `CHECKIN_HOME`）／输出当前版本号 |

### 浏览器安装、云端迁移与升级

| 参数 | 说明 |
| --- | --- |
| `--install-browser [--only-shell \| --no-shell] [--if-missing]` | 下载 Chromium 内核（无头 Linux 推荐 `--only-shell`，桌面单内核推荐 `--no-shell`） |
| `--install-browser-deps` | 安装 Linux 浏览器系统依赖（需要 `root` / `sudo` 权限） |
| `--export-data <路径> [--no-messager] [--no-history]` | 离线导出跨平台云端迁移包（支持排除语料与历史瘦身） |
| `--import-data <路径> [--no-cloud-adapt] [--headless]` | 校验完整性并原子导入迁移包，自动适配当前主机代理、内存并发与无头模式 |
| `--inspect-bundle <路径>` | 只读校验迁移包 SHA-256 清单并预览内含账号与会话摘要 |
| `--adapt-cloud [--headless]` | 幂等适配当前主机环境（清理未监听回环代理、不可用渠道与低内存并发） |
| `--pack-cloud-ready <路径> [--app-dir <目录>] [--with-browser]` | 生成纯净无锁的 Windows 云端开箱即用部署包（可选内嵌单一浏览器内核） |
| `--check-update` / `--update` | 检查并安全下载校验 GitHub 最新正式版完成原子升级（Windows 支持退出后无锁替换） |

---

## 常见问题

<details>
<summary><strong>结果中的「已确认」「待核对」「失败」有什么区别？待核对能直接重发吗？</strong></summary>

- **已确认**：已捕获明确归属本账号的成功回复、弹窗或按钮更新（或同共用系统已代签完成）。
- **待核对**：消息已发出，但暂未收到可归属本账号的明确结果。**请先点击「补查反馈」做只读核验**，不要盲目重发。
- **失败**：执行过程出现导航、权限或交互错误；系统严格区分「未发送失败」与「发送后失败」，不会误重发已发出的会话。

</details>

<details>
<summary><strong>需要配置代理或 VPN 吗？云端开启代理后仍提示连不上怎么办？</strong></summary>

运行主机需能访问 Telegram Web。程序会自动探测系统代理（含 Windows 多用户注册表 / PAC / WinHTTP）、环境变量与常见本地端口，也支持在「账号与规则」配置全局或账号级独立代理，并提供一键测通 Telegram / GitHub 工具。若确需绕过任务前代理连通性预检，可在全局设置勾选**跳过执行前网络代理预检（`skip_proxy_preflight`）**直接由浏览器连接。

</details>

<details>
<summary><strong>群聊输入框里原本没发出的草稿会被覆盖吗？</strong></summary>

不会。进入会话执行前程序会自动备份并清空现有草稿，执行结束后无论成功、失败或中途取消，都会按原账号、原群与原话题恢复草稿交由 Telegram 云端保存。若因界面状态变化无法可靠恢复，本地备份会完整保留并在工作台醒目提醒。

</details>

<details>
<summary><strong>如何升级到新版本？会覆盖账号登录态和配置吗？</strong></summary>

不会覆盖。可在「定时与通知」点击一键检查并自动更新（校验 `.sha256` 与清单哈希后原子替换并平滑重启，Windows 自动使用退出后独立无锁替换器并支持失败回滚），也可退出程序后直接替换程序目录。独立发行包的用户数据与登录态均保存在独立系统目录中，升级过程不会触碰。

</details>

<details>
<summary><strong>手机浏览器打开 <code>/m</code> 提示 <code>net::ERR_CONNECTION_REFUSED</code> 怎么办？</strong></summary>

1. **开启外部监听**：默认仅监听 `127.0.0.1:8577`。点击桌面顶栏「**手机遥控**」→ 直接点**「一键开启局域网访问并重启」**切换为 `0.0.0.0` 并自动生成记住 `gui_token`（若受 systemd `CHECKIN_GUI_HOST` 锁定，按提示修改 `/etc/telegram-checkin.env` 并重启服务）。
2. **公网 IP、防火墙与代理**：云主机网卡通常仅展示 `10.x` / `172.x` 内网 IP，外网扫码请在弹窗点击**「探测公网 IP」→「保存为默认地址」**（持久化至 `gui_public_url`），并在系统防火墙与云安全组放行 `8577/tcp`；服务器代理建议使用系统代理模式而非 TUN 全局劫持回包，手机端代理请将目标 IP 加入绕过列表。

</details>

<details>
<summary><strong>为什么自动发言需要授权？会影响每日签到吗？</strong></summary>

完全不影响。基于真实 Telegram 数字 UID 的 Ed25519 离线签名授权**仅限制自动群聊发言任务的启动与发送**，每日签到、只读补查、草稿恢复与通知推送永久免费且不受限制。已登录账号会自动离线读取本地 Chromium LevelDB 提取 UID，在授权管理弹窗粘贴 `TCML1...` 授权码即可离线激活生效。

</details>

<details>
<summary><strong>可以在多台设备上同时运行同一个账号的自动签到吗？</strong></summary>

请避免这样做。同一账号在多台主机同时开启每日定时调度会导致会话互相挤占或重复发送；迁移到云服务器后请关闭旧本机的定时任务。

</details>

---

## 相关文档与许可证

**[配置与判定参考](docs/CONFIGURATION.md)** · **[云服务器部署指南](docs/CLOUD.md)** · **[版本更新记录](CHANGELOG.md)** · **[CC BY-NC 4.0 License](LICENSE)**

本项目基于 [Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](LICENSE) 协议开源发布（署名-非商业性使用，严禁任何商业用途），为独立开源工具，与 Telegram 官方无隶属关系。
