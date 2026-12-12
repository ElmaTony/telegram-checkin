<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin 图标">

  <h1>Telegram Checkin</h1>

  <p>
    <strong>简体中文</strong> · <a href="README_EN.md">English</a>
  </p>

  <p><strong>面向个人多账号的 Telegram Web 全链路自动化工作台</strong></p>
  <p>无需申请 <code>api_id</code> / <code>api_hash</code> · 支持桌面端与低配 Windows / Linux 云服务器 7×24 小时无人值守常驻</p>

  <p>
    <a href="#安装与启动"><strong>下载 v1.7.1</strong></a> ·
    <a href="#核心能力">核心能力</a> ·
    <a href="#云端全链路流程">云端全链路</a> ·
    <a href="#界面预览">界面预览</a> ·
    <a href="#云服务器部署与免重扫迁移">云端部署</a> ·
    <a href="#命令行参考">命令行参考</a> ·
    <a href="CHANGELOG.md">更新记录</a>
  </p>

  <p>
    <a href="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml"><img src="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml/badge.svg" alt="Build"></a>
    <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab" alt="Python 3.11+">
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-4a607a" alt="Windows | macOS | Linux">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-137347" alt="MIT License"></a>
  </p>

  <br>

  <img src="docs/assets/workbench.png" width="880" alt="Telegram Checkin 签到工作台界面">

  <p><sub>图示均为匿名示例数据 · 内置 Graphite 石墨日间与夜间双主题</sub></p>
</div>

---

## 核心能力

| 模块 | 核心设计 |
| --- | --- |
| **免 API 凭据与全类型会话** | 基于 Playwright 驱动真实浏览器操作 Telegram Web K，扫码一次即可持久保持登录；支持普通群组、只读频道、私聊机器人及**论坛话题（Forum Topics）**自动识别与精准定位；支持账号与群组**独立启停、账号级独立网络代理（`web_proxy`）、单群等待时间及跨账号批量补签与批量只读补查**。 |
| **六种方式与共用系统** | 支持文字、口令、仅按钮、口令＋多级按钮、图片＋文字、仅图片及多步顺序动作串联；支持多行随机文案、`{n}` / `X` 数字通配判定词，以及**共用签到系统**（主群优先执行，一处确认成功即全组共享完成）。 |
| **证据归属与防盲目重发** | 以消息 ID 与发送时间边界为准绳，联合捕获关联回复、模态弹窗、Toast 与原按钮消息更新（保留瞬时闪现及群管秒删指令证据），严格区分**成功 / 待确认 / 失败**；当日已发出或状态不明的目标优先只读补查，绝不盲目重发。 |
| **云端草稿无损恢复** | 进入会话前自动备份并剪切输入框已有草稿，无论签到成功、异常失败或中途取消，均原样恢复至原账号、原群与原话题交由 Telegram 云端保存；无法可靠恢复时保留本地备份并醒目告警。 |
| **云端 6 步全链路闭环** | 内置独立 IANA 时区每日调度，自动完成**发言锁避让 → 主轮签到 → 0 发送瞬时故障冷却补试 → 待核对项延迟只读补查 → Server酱微信汇总推送 → 自动恢复发言与触发联动任务**，并具备调度锁平滑自愈接管能力。 |
| **多账号并发防风控发言** | 支持多账号真正并行独立发言、整套方案定时预约（单次 / 每日 / 每周周几，可选设定**每日最晚停止时间**到点安全停发且不加速压缩间隔，已发消息仍正常自动撤回）与子时段最低条数（`min_count`）约束、签到任务准点联动、自定义语料长文拆句与跨轮去重（公开源码零预置句子）、官方限流熔断微信告警，以及多重身份与正文核验的延时自动撤回。 |
| **低配云主机省资源与热更新** | 专为 1–2G 低配 Windows / Linux 云服务器提供**轻量省资源浏览器模式**（禁用硬件 GPU 并保留软件回落防崩溃、禁群音视频贴纸自动解码、防 Windows RDP 断开降频、限制渲染进程与磁盘缓存）与零重复磁盘解析轮询；所有涉及连接 Telegram 的任务在启动浏览器前自动执行**VPN/代理连通性预检**（内置 `certifi` CA 与系统证书融合校验及仅证书差异只读二段复核，支持 Windows 多用户系统代理、PAC、TUN 双栈与本地端口自动发现，亦可在全局设置勾选 `skip_proxy_preflight` 跳过预检，并在设置与云端面板提供一键测通 Telegram / GitHub），同版单内核复用避免跨模式切换破坏会话；内置系统及本地端口（含 HTTP/HTTPS/SOCKS5）代理优先加速、`256 KB` 断点进度与取消支持、`.sha256` + 清单校验增量热更新与 304 异常自愈，Windows 支持退出后无锁外部替换器、残留驱动清理与失败完整回滚。 |

---

## 云端全链路流程

启用每日自动调度后，服务在云端按以下 6 个阶段全自动闭环运转，兼顾容错率与零误重发红线：

```mermaid
flowchart LR
    A["1. 准点触发与发言避让"] --> B["2. 多账号受控并发签到"]
    B --> C["3. 未发瞬时故障冷却补试"]
    C --> D["4. 待核对项延迟只读补查"]
    D --> E["5. 微信结果汇总推送"]
    E --> F["6. 恢复发言与准点联动"]
```

- **严格防重发边界**：自动补试（`auto_retry_failed`）仅针对确凿 `0` 发送、`0` 点击且非冻结、非禁言、非未登录、非配置错误的瞬时网络或加载超时项；凡已发出或状态不明的会话一律只走只读补查（`auto_recheck`）。
- **低配主机一键调优**：在「定时与通知」页点击**「一键套用低配云端推荐配置」**，即可一键配齐后台无头、轻量省资源内核、单并发防内存溢出与全链路容错策略。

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

## 安装与启动

### 方式一：独立发行包（推荐，免安装 Python）

前往 **[Latest Release](https://github.com/ElmaTony/telegram-checkin/releases/latest)** 下载对应平台压缩包并完整解压（建议核对同名 `.sha256` 校验文件）：

| 平台与架构 | 发行包文件名 |
| --- | --- |
| Windows x64 | `telegram-checkin-v*-windows-x64.zip` |
| Linux x64 | `telegram-checkin-v*-linux-x64.tar.gz` |
| Linux ARM64 | `telegram-checkin-v*-linux-arm64.tar.gz` |
| macOS Apple Silicon | `telegram-checkin-v*-macos-arm64.tar.gz` |
| macOS Intel | `telegram-checkin-v*-macos-x64.tar.gz` |

首次运行先安装浏览器内核，再启动控制台：

```powershell
# Windows (PowerShell) —— 单内核精简安装（免下载重复 headless_shell）
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

```bash
# macOS / Linux（无图形桌面的 Linux 云服务器可追加 --only-shell 立省约 200 MB）
./telegram-checkin --install-browser
./telegram-checkin
```

启动后浏览器访问 **[http://127.0.0.1:8577](http://127.0.0.1:8577)**。

> [!NOTE]
> 运行主机需能访问 Telegram Web。Linux 若缺少浏览器系统依赖库，请先执行 `sudo ./telegram-checkin --install-browser-deps`；macOS 独立包暂未经过 Apple 公证签名，首次运行请在系统隐私与安全性设置中放行。

### 方式二：从源码运行（Python 3.11+）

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

### 四步快速上手

1. **添加账号并登录**：在「账号与规则」新增账号并保存；支持桌面窗口扫码、**无头云服务器网页端直接远程扫码 + 两步验证（2FA）**，或直接导入本机迁移包免扫码登录。
2. **选取会话与动作**：从 Telegram 会话列表勾选目标群组、频道或机器人（论坛群自动列出话题供选择），按需设置签到方式、多步动作与专属判定词。
3. **执行与证据核验**：在「签到工作台」一键执行全部待办、单账号或**多选指定群聊批量补签／只读补查**，在右侧详情栏实时查看关联回复与消息 ID 证据。
4. **开启全链路自动化**：在「定时与通知」开启每日计划（低配云服务器可点**一键套用低配云端推荐配置**），填入 Server酱 `SendKey` 并发送测试通知确认送达。

---

## 云服务器部署与免重扫迁移

支持将桌面端已登录的多个账号会话离线打包迁移至 **Windows 云服务器** 或 **Linux 云服务器**，免去重新扫码并保留当日防重发账本（私有分类语料 `data/local-corpus.json` 永不随任何迁移包外传）：

### 1. 在本机离线导出精简迁移包

```powershell
# 导出仅含账号离线登录态与签到规则的超轻量迁移包（排除发言语料与历史 CSV，仅数十 KB）
.\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history

# 或一键生成 Windows 云服务器开箱即用包（含独立程序、离线会话、自适配启动与开机自启脚本）
.\telegram-checkin.exe --pack-cloud-ready TelegramCheckin-Cloud-Ready.zip --app-dir .\ --no-messager
```

### 2. Windows 云服务器上线（1–2G 低配友好）

- **开箱即用包**：解压至英文目录（如 `C:\TelegramCheckin`）后双击 `Start-GUI.bat`——自动清除未监听的旧本地回环代理配置并恢复系统/端口自动探测、按物理内存收敛并发上限、开启轻量省资源内核、关闭 CMD `QuickEdit` 误触点击挂起、仅在缺失时按需安装单内核 Chromium 并启用单实例锁保护；后台无桌面常驻可运行 `Run-Headless-Service.bat`；右键以管理员运行 `Install-AutoStart-Task.bat`（搭配 `Install-AutoStart-Task.ps1`）即可注册**无需人工 RDP 登录、解除 72 小时运行时长限制且失败自动重启**的系统开机自启任务（加 `/logon` 可切换为桌面登录触发）。
- **独立发行包**：解压官方 `windows-x64.zip` 后，可在网页端直接点击「导入云端迁移数据包」上传 `.zip`，或执行 `.\telegram-checkin.exe --import-data cloud-bundle.zip`。

### 3. Linux 云服务器一键部署（Ubuntu 22.04 / 24.04）

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
# 自动安装轻量无头内核 (--only-shell)、导入适配迁移包、全检环境并注册 systemd 守护服务（1-2G 主机推荐加 --swap 2048）
sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
```

日常可通过 SSH 本地端口转发安全访问远程工作台：`ssh -L 8577:127.0.0.1:8577 user@server`（对外监听非回环地址时强制要求配置 `CHECKIN_GUI_TOKEN`）。完整运维细节请参阅 **[云端部署指南](docs/CLOUD.md)**。

---

## 命令行参考

| 参数 | 功能说明 |
| --- | --- |
| *(无参数)* / `--gui` | 启动 Web 工作台与内置全链路定时调度服务（默认监听 `127.0.0.1:8577`） |
| `--schedule` | 纯命令行无界面常驻运行全链路定时服务（与 `--gui` 二选一，勿同时运行） |
| `--run` | 立即执行一轮签到后退出（可配合 `--account <账号名>` 指定单账号） |
| `--recheck` | 只读补查今日待确认会话，绝不重新发送消息（可配合 `--account <账号名>`） |
| `--probe` | 只读体检账号登录有效性、目标会话与话题可达性（不发送任何消息） |
| `--status` | 秒级离线输出版本、登录态、待注入会话、今日统计、定时与发言状态的 JSON 快照 |
| `--doctor --browser --network` | 全面诊断网页资源、数据目录权限、时区、无头浏览器启动与 Telegram Web 连通延迟 |
| `--install-browser` | 安装 Chromium 内核（无桌面云端推荐 `--only-shell`；桌面单内核推荐 `--no-shell`） |
| `--export-data <路径>` | 并行离线导出 SHA-256 去重瘦身迁移包（支持 `--no-messager`、`--no-history`） |
| `--import-data <路径>` | 校验清单哈希后导入迁移包，自动适配云端代理、浏览器渠道、无头与低内存并发 |
| `--inspect-bundle <路径>` | 只读校验迁移包完整性并查看账号与已授权会话摘要 |
| `--adapt-cloud` | 幂等检测并自动适配当前主机的失效回环代理、浏览器渠道、轻量模式与并发上限 |
| `--pack-cloud-ready <路径>` | 生成纯净无锁的独立版云端开箱即用包（可选 `--with-browser` 内嵌单内核离线启动） |
| `--check-update` / `--update` | 检查 GitHub Release 正式版，按代理优先加速下载并在强校验 `.sha256` 与清单后增量或无锁替换升级 |
| `--notify-test` | 基于当前已保存结果发送一次 Server酱微信推送样式预览（不触发签到） |
| `--home <目录>` | 覆盖默认持久化数据目录（等效于环境变量 `CHECKIN_HOME`） |

---

## 安全边界与数据目录

- **三态结果与防重发铁律**：**成功**代表已取得明确归属本账号的成功证据（或同共用系统代签完成）；**待确认**代表已发出但暂未捕获可归属回执，应优先点击「只读补查」而非盲目重发；**失败**代表导航、权限或交互异常，系统严格区分「未发送失败」与「发送后失败」。
- **官方风控保护与熔断**：群聊发言强制句间间隔 `≥ 3` 秒、独立定时时段与每日签到间隔 `≥ 30` 分钟；遇群慢速模式自动冷却等待，遇账号冻结、禁言或 Telegram 官方限流（`FROZEN` / `PEER_FLOOD` / 长时或连续 `FLOOD_WAIT`）立即安全熔断并推送告警。
- **持久化数据隔离**：源码模式默认将数据存放在项目根目录；独立发行包默认存放在系统用户数据目录（支持 `--home` 或 `CHECKIN_HOME` 自定义），自动更新与程序目录升级绝不覆盖用户数据：
  - **Windows**：`%LOCALAPPDATA%\TelegramCheckin`
  - **Linux**：`~/.local/share/telegram-checkin`（遵循 `XDG_DATA_HOME`）
  - **macOS**：`~/Library/Application Support/TelegramCheckin`

> [!IMPORTANT]
> 数据目录及导出的云端迁移包内含 `config.yaml`、Telegram 浏览器登录会话、`data/secrets.json`（SendKey）与签到状态记录，属于高度敏感的个人凭据，请妥善保管并切勿上传至任何公开仓库；同一账号切勿在多台设备上同时开启自动调度。

---

## 深入文档

**[配置与判定参考](docs/CONFIGURATION.md)** · **[云服务器部署指南](docs/CLOUD.md)** · **[版本更新记录](CHANGELOG.md)** · **[MIT License](LICENSE)**
