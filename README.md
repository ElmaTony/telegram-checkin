<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin 图标">

  <h1>Telegram Checkin</h1>

  <p>
    <strong>简体中文</strong> · <a href="README_EN.md">English</a>
  </p>

  <p><strong>面向个人多账号的 Telegram Web 自动化签到工作台</strong></p>
  <p>无需申请 API ID / API Hash，支持桌面端与 Windows / Linux 云端常驻，内置全链路无人值守自动化、只读证据补查、草稿无损恢复与微信汇总推送。</p>

  <p>
    <a href="#下载安装"><strong>下载 v1.6.5</strong></a> ·
    <a href="#核心特性">核心特性</a> ·
    <a href="#界面预览">界面预览</a> ·
    <a href="#快速上手">快速上手</a> ·
    <a href="#结果与安全机制">安全机制</a> ·
    <a href="docs/CLOUD.md">云端部署</a> ·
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

  <p><sub>图示为匿名示例数据 · 支持 Telegram Sky 浅色 / 夜色双主题</sub></p>
</div>

---

## 核心特性

| 能力 | 说明 |
| --- | --- |
| **多账号与全类型会话** | 支持普通群组、只读频道、私聊机器人与**论坛话题（Forum Topics）**；添加会话时自动识别论坛话题并支持虚拟长列表滚动定位；工作台支持**跨账号多选群聊批量补签与批量只读补查**。 |
| **六种方式与多步串联** | 支持文字、口令、仅按钮、口令＋按钮、图片＋文字、仅图片及多步动作组合，支持随机文案、`{n}` / `X` 数字通配判定词，以及**共用系统主群优先与结果代签**。 |
| **证据驱动与防盲目重发** | 联合监测机器人回复、模态弹窗、非模态 Toast 与原按钮消息编辑（非破坏式 `MutationObserver` 保留静默群秒删与闪现气泡证据，并优先匹配明确结果词），严格区分「成功 / 待确认 / 失败」；当天已发或状态不明的目标优先只读补查，不盲目重发。 |
| **云端草稿无损保护** | 进入会话前先备份并清空已有草稿，无论成功、失败或中途取消均恢复至原账号、原群与原话题；无法可靠恢复时保留本地备份并明确提示。 |
| **防风控群聊定量发言** | 支持**多账号真正并行独立发言**（`messager_max_concurrency` 上限 `1–10`，默认 `3`，同账号预约撞车自动到点认领排队、跨账号扫描与清理互不阻塞、错峰启动浏览器，批间休息释放并发槽位并支持单账号或全部暂停／继续／停止／断点续发）；已保存预设**置顶展示并默认载入**，支持方案命名管理与「加入签到任务」工作台联动（若方案配置了 `once`/`daily`/`weekly` 整套预约或特定时间段，签到完成后亦**严格按预约时间准点发送**，绝不提前抢跑）；特定子时段支持最低条数（`min_count`）保障并全场景展示预计完成时间；支持高达 `5000` 条定量计划、`500` 条每批与 `5000` 条自定义语料池（公开版不含预置语料，支持手动编辑、「长文拆句」、`.txt` 导入及按需从本机被忽略的 `data/local-corpus.json` 动态加载短句分类，支持 `3000` 条跨轮防重）；严格对齐 Telegram 官方限流熔断并支持经 **Server酱** 推送风控告警；延时撤回兼容超级群偏移 ID 路由跳转与最新版 Web K 连字菜单，通过八重身份与正文核验防误删。 |
| **云端全链路任务与自动更新** | 极简「定时与通知」面板内置 **6 步全链路无人值守闭环**（发言自动避让签到锁 → 主轮签到 → 确凿 0 发送瞬时超时项自动冷却补试 → 已发待核对项延迟只读补查 → 微信汇总推送 → 恢复被避让发言并触发联动/预约发言），调度锁支持平滑自愈接管且服务重启默认自动接续中断发言；内置低配 Windows / Linux 云主机**轻量省资源浏览器模式**（禁软渲染 GPU、禁群音视频贴纸自动解码、防 RDP 断开降频、限制渲染进程与磁盘缓存）与高频状态内存快照缓存；内置 SHA-256 + 清单双重校验安全自动更新（支持单实例防双绑、Keep-Alive 排空与全平台平滑自重启重连）。 |
| **云端跨平台迁移与远程扫码** | 支持无图形桌面云服务器**直接在网页工作台远程扫码登录与两步验证（2FA）**、网页端一键上传导入迁移包与**一键云端环境／Telegram 网络连通性及账号就绪自检**；支持多账号并行提取与高度瘦身的 `--export-data`（自动按 SHA-256 去重引用图片并剥离冗余缓存，支持 `--no-messager` 排除语料、`--no-history` 排除历史记录）与 `--pack-cloud-ready` 一键生成纯净无锁的云端开箱即用包；`--import-data` 与 `--adapt-cloud` 支持在 Windows / Linux 云主机全自动清理未监听的旧回环代理、适配不可用浏览器渠道并按低配内存收敛并发上限，支持 `--only-shell` / `--no-shell` 单内核浏览器精简复用。 |

---

## 界面预览

### 定时计划与微信通知
<img src="docs/assets/automation.png" width="880" alt="定时计划与微信通知">

<details>
<summary>展开查看：论坛话题选择弹窗</summary>

<br>

<img src="docs/assets/topic-picker.png" width="880" alt="论坛话题选择">

</details>

---

## 下载安装

### 方式一：独立发行包（推荐，免安装 Python）

前往 **[Latest Release](https://github.com/ElmaTony/telegram-checkin/releases/latest)** 下载对应系统的独立包，解压后保留完整目录结构（建议核对同名 `.sha256` 校验文件）：

| 操作系统与架构 | 下载文件 |
| --- | --- |
| Windows x64 | `telegram-checkin-v*-windows-x64.zip` |
| macOS Apple 芯片 | `telegram-checkin-v*-macos-arm64.tar.gz` |
| macOS Intel | `telegram-checkin-v*-macos-x64.tar.gz` |
| Linux x64 | `telegram-checkin-v*-linux-x64.tar.gz` |
| Linux ARM64 | `telegram-checkin-v*-linux-arm64.tar.gz` |

进入解压目录，首次安装 Chromium 浏览器后再启动工作台：

```powershell
# Windows (PowerShell)
.\telegram-checkin.exe --install-browser
.\telegram-checkin.exe
```

```bash
# macOS / Linux
./telegram-checkin --install-browser
./telegram-checkin
```

启动后在浏览器打开 **[http://127.0.0.1:8577](http://127.0.0.1:8577)**。

> [!NOTE]
> 运行设备需可访问 Telegram Web。Linux 如缺少浏览器系统依赖，请先执行 `sudo ./telegram-checkin --install-browser-deps`；macOS 独立包暂未经过 Apple 签名与公证，首次运行需在系统设置中允许打开。

### 方式二：从源码运行（Python 3.11+）

```bash
git clone https://github.com/ElmaTony/telegram-checkin.git
cd telegram-checkin
```

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe app.py
```

```bash
# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python app.py
```

Linux 源码部署安装浏览器系统库可使用 `playwright install --with-deps chromium`。Windows 源码用户日常可直接双击 `start_gui.bat` 启动控制台。

### 常用命令行参数

| 参数 | 用途 |
| --- | --- |
| *(无参数)* / `--gui` | 启动本地 Web 工作台与内置定时服务（默认 `http://127.0.0.1:8577`） |
| `--run` | 立即执行一次全量签到（可配合 `--account 名称` 仅运行单个账号） |
| `--recheck` | 只读补查今日未确认的会话（不重发；可配合 `--account 名称`） |
| `--probe` | 只读体检已配置账号登录与目标会话（不发送；可配合 `--account 名称`） |
| `--schedule` | 以纯后台命令行模式常驻运行每日定时计划（不启动 GUI） |
| `--login 账号名` | 打开可视浏览器为指定账号扫码登录 Telegram Web（无桌面服务器可在网页控制台使用远程扫码） |
| `--install-browser` | 下载 Chromium 浏览器（无桌面云端可加 `--only-shell` 立省约 200 MB；桌面单内核可加 `--no-shell`） |
| `--doctor --browser` | 检查资源完整性、数据目录权限、时区数据库与 Chromium 启动状态（追加 `--network` 可测试 Telegram Web 连通性） |
| `--status` | 秒级只读巡检本地版本、账号登录态、待注入离线会话、今日签到统计、定时计划与发言任务状态 |
| `--notify-test` | 使用已保存结果测试 Server酱 微信推送（不触发签到） |
| `--export-data 路径` | 并行离线导出精简云端迁移包（`.zip`，支持 `--no-messager` 排除语料、`--no-history` 排除历史记录） |
| `--import-data 路径` | 校验 SHA-256 清单后导入迁移包，全平台自动清理未监听死回环代理、不可用浏览器渠道并适配低内存并发 |
| `--inspect-bundle 路径` | 只读校验云端迁移包完整性并输出账号、登录会话与文件摘要 |
| `--adapt-cloud` | 幂等检测并自动适配当前云主机代理、无头模式、浏览器渠道与内存并发上限 |
| `--pack-cloud-ready 路径` | 一键打包纯净无锁的 Windows/独立版云端开箱即用包（默认轻量免缓存，可选 `--with-browser` 内嵌单内核） |
| `--check-update` / `--update` | 检查 GitHub Release 新版并执行校验后原子原地更新（保留用户配置与账号数据） |
| `--home 路径` | 指定自定义数据目录（等同于设置环境变量 `CHECKIN_HOME`） |

---

## 快速上手

1. **添加并登录账号**：进入「账号与规则」，新增账号并保存配置，点击登录并在弹出的浏览器窗口扫码登录 Telegram Web。
2. **添加会话与签到规则**：在对应账号下从 Telegram 会话列表选取群组、频道或机器人，设置签到方式、内容与成功／失败关键词；论坛群自动识别并选择目标话题。
3. **执行与核对**：回到「签到工作台」，支持全量、单账号、单会话或**勾选多个群聊跨账号批量补签／批量补查**；勾选「显示签到过程」可实时观察浏览器操作。
4. **配置定时与通知**：进入「定时与通知」，设定每日执行时间、运行时区与账号范围，填入 Server酱 `SendKey` 并先发送测试通知验证送达。

> 定时计划默认关闭；开启后程序（Web 工作台或 `--schedule` 服务）需保持运行。

---

## 结果与安全机制

| 状态 | 含义与建议处理 |
| --- | --- |
| **成功** | 已捕获可归属于本账号的明确成功反馈，且满足配置的全部步骤或共用系统代签条件。 |
| **待确认** | 已有发送记录，但反馈证据尚不足以确认结果；建议先点击**只读补查**，避免盲目重发。 |
| **失败** | 打开会话、话题定位、发送或按钮交互阶段出现异常；先展开详情与发送记录排查原因。 |

- **草稿无损恢复**：进入会话后先备份并清空原草稿，签到结束、失败或中途取消均会恢复原草稿；若无法可靠恢复，保留本地备份并提示核对。
- **防盲目重发与防风控熔断**：同日已发送或发送状态不明的会话不会在定时任务中自动重发，单群手动执行／重签自动跳过微信推送；群聊慢速模式自动等待冷却后继续，检测到账号冻结、全员禁言或 Telegram 官方限流（`FROZEN` / `PEER_FLOOD` / 连续或长时 `FLOOD_WAIT`），以及群聊发言句间间隔低于 `3` 秒／独立定时时间段与每日签到间隔不足 `30` 分钟时立即拦截或熔断停止。

### 数据目录与升级

源码运行默认将数据保存在项目目录，独立发行包默认使用以下持久数据目录（均支持 `--home` 或 `CHECKIN_HOME` 覆盖）：

| 操作系统 | 独立包默认数据目录 |
| --- | --- |
| Windows | `%LOCALAPPDATA%\TelegramCheckin` |
| macOS | `~/Library/Application Support/TelegramCheckin` |
| Linux | `~/.local/share/telegram-checkin`（遵循 `XDG_DATA_HOME`） |

> [!IMPORTANT]
> 数据目录包含 `config.yaml`、`data/` 登录凭据、`data/secrets.json`（SendKey）、状态文件与签到历史，属于个人敏感数据，请勿公开上传。升级前请先退出程序并备份数据目录。

---

## 云端部署与免扫码迁移

支持在 Ubuntu 22.04 / 24.04（x64 / ARM64）及 Windows 云服务器上运行：无图形桌面主机可直接在网页控制台完成远程二维码扫码与 2FA 两步验证登录、一键上传导入云端迁移包或执行环境与网络自检；Linux 可通过 `deploy/install-cloud.sh` 一键部署并用 systemd 常驻（默认回环监听 `127.0.0.1:8577` 且程序目录归属服务用户支持在线升级），Windows 带图形界面云服务器可直接解压官方独立包并导入 `--no-messager` 导出的无语料迁移包（免重新扫码且绝不外传本地私有语料）：

```bash
sudo bash deploy/install-cloud.sh --bundle /path/to/cloud-migration-bundle.zip
```

完整安装、迁移校验、SSH 隧道访问与自动更新重启配置见 **[云端部署指南](docs/CLOUD.md)**。

---

## 相关文档

**[配置参考](docs/CONFIGURATION.md)** · **[云端部署指南](docs/CLOUD.md)** · **[更新记录](CHANGELOG.md)** · **[MIT License](LICENSE)**
