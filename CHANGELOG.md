# 更新记录

## 1.20.0 — 2027-01-02

- **签到核心稳定性与防重发红线深度加固**（`web_engine.py`、`core/runner.py`、`core/logic.py`、`core/locks.py`、`core/proxy.py`、`checkin.py`）：
  - **临时浮点 ID、派发后防重发与渲染假死自愈**：新增 `_short_mid_float()` 统一解析带超级群 `2^32` 偏移的临时浮点 `data-mid` 并覆盖 `_track_sent_mid()`、`_has_new_outgoing_since()`、`watch_new_incoming()` 与 `_SEND_RESTRICTION_JS`；`_raise_if_unsent_restricted()` 在 `_dispatch_attempted` 置位后仅允许 `.is-error` 气泡（`send_error`）标为明确未发送，其余慢速/限流/冻结一律保守置 `sent=None, uncertain=True` 严防重发；`_click_send_button()` 将 `before_send` 检查点推迟至真正命中发送按钮前；新增 `probe_page_responsive()` 在每群开始前探测渲染进程假死并自动触发零发送重建；`close()` 超时按当前账号 `--user-data-dir` 精准清理 Windows 残留 Chromium 进程树防止锁死 Profile。
  - **路由、发送、按钮与草稿全链路健壮性**：`is_logged_in()` 放宽 Web K 纠偏上限至 3 次，登录凭证落盘等待与 `_navigate()` 壳节点等待更充裕；`_CHAT_VIEW_JS` 与 `_SEND_RESTRICTION_JS` 反向优先取最新 `.chat.active`；`_open_by_search()` 截断长群名动态拉宽超时，`_enter_topic()` 与 `watch_new_incoming()` 统一展开超级群 `mid`，`@username` 改用词边界匹配；`_scroll_chat_bottom()` 私聊兜底要求加载器消失且满足最小等待时间消除冷启动空快照；`send_image()` 补齐发前清遮罩与说明文字 DOM 完整性核验；`click_button()` 点击前实时重采、`read_button_popup()` 兼容更多弹窗样式、`collect_feedback_history()` 凭 `baseline_max_mid` 免疫时钟偏移、`recover_sent_mids()` 放宽时钟上限；草稿恢复区分普通 Emoji 与非 Emoji 原子、识别自动补全 `@` 残留并在删备份前用 `_CONN_STATE_JS` 复核 Telegram 实时在线态。
  - **执行器状态保护、锁重试、代理探活与跨午夜调度**：`core/runner.py` 合并保留多步 `draft_warning`，为 `_store()` 新增 `preserve_prior_mark` 防止手动单群重签 0 发送失败误抹当日已有成功标记，派发后取消/冻结/掉线及反馈阶段异常保底 `unconfirmed` 且允许 `sent=None` 经只读补查转正，外层异常保留类名识别永久失败；`core/logic.py` 放宽 `recheck_eligible()`、补齐草稿暂存失败标记并扫描 `unconfirmed` 动作 `warning` 中的冻结熔断信号；`core/locks.py` 纳入 Windows 打开句柄共享冲突（`winerror 32/33`）自动重试；`core/proxy.py` 收紧 HTTP 探活仅放行 `200–399` 并禁止同端口 `socks5` 失败后降级 `socks4`；`checkin.py` 取得 `round.lock` 后重校准当日跨午夜边界。
- **后端控制面、群聊发言、语料、更新、迁移与日志脱敏修复**（`gui.py`、`core/messager.py`、`core/messager_corpus.py`、`core/updater.py`、`core/migration.py`、`core/log.py`、`app.py`）：
  - **并发门禁与协议级来源校验**：`gui.py` 加固 `api_status()` 容错畸形 `config.yaml`、`api_config_save()` 剥离只读派生键 `_effective_low_resource_mode`，并在配置保存/删会话/删账号/云端导入临界区同步置位 `BOT['busy']` 消除与发言调度的 TOCTOU 竞态；升级 `_allowed_origins()` 严格校验 `(scheme, netloc)` 仅在回环peer下采信 `X-Forwarded-Proto`。
  - **群聊发言续发、冲突校验与语料安全**：`core/messager.py` 修复 `_rebuild_resumable_segments()` 不再把已过期子时段配额回灌到 `immediate` 段；`_run_loop()` 将语料解析移入保护块并校验空池，`stop()` 兜底清理已结束/僵死任务槽；`validate_messager_task()` 默认严检整套方案预约与每日签到 ±30 分钟冲突，`save_tasks()` 为 `once` 单次预约自动固化 `once_anchor_date`；调度与撤回任务统一避让账号忙碌态；`core/messager_corpus.py` 优先支持 UTF-32/UTF-16 BOM 解码并拦截含 `\x00` 损坏文本。
  - **平滑升级、云开箱包与堆栈脱敏**：`core/updater.py` 刷新延迟替换计划时同步更新 `relaunch_cmd`/`relaunch_cwd`/`show_console`，为异步更新绑定 `_run_token` 防并发错清进度，`app.py --update` 补齐替换拉起失败回落；`core/migration.py` 在 `--with-browser` 缺失 Windows 内核时显式报错，仅内嵌 `headless_shell` 时自动切 `--only-shell`；`core/log.py` 新增 `_ProxyRedactFormatter` 同步脱敏异常堆栈中的代理凭据。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路系统修复**（`static/core.js`、`static/app.js`、`static/mobile.js`、`static/messager.js`、`static/automation.js`、`static/views.js`、`static/workbench.js`）：
  - **桌面端 `/` 全链路交互修复**：移除 `set-theme` 遗留的废弃函数调用修复切主题 `ReferenceError`；为全量配置/定时/检测/导入异步链新增 `authEpoch` 与 `reqSeq` 守卫防止锁屏后慢响应覆写界面；开启远程访问提交期间免误触发 401 锁屏；修复轮询重绘误清日志搜索框、编辑聚焦态云体检按钮失效、状态驱动控制按钮失败后卡死禁用态及规则页搜索过滤态「移出系统」误改隐藏行；群聊页新增脏草稿切换二次确认弹窗、切账号自动解绑运行中预设并清空目标群、多号并发识别 UID 互斥锁、优化运行卡与预约栏局部无抖动更新及聚焦保护，并补齐定时页加载失败重试卡与历史筛选失败回滚。
  - **移动端 `/m` 全链路交互修复**：修复预约倒计时调用 `patchReservationCountdowns()` 传参错位导致每秒归零的缺陷；修复详情抽屉读取不存在字段导致回执证据分类与标签错误的问题（对齐 `item.source` 精确映射）；重构底部抽屉历史栈为单源幂等 `unwindSheetHistory()` 状态机，根治重复 `history.back()` 退页与历史栈泄漏；为签到/补查/体检/扫码等抢占任务增补共享并发锁 `bot-job-launch` 防弱网误触重发；补齐延迟局部刷新保留展开日志与滚动位置、系统页定时脏态同步更新窗口/升级信息、授权写操作防竞态及锁定态全字段复位。
- **前端样式缺陷修复与双端视觉层级精雕（保持零动效与零模糊）**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`）：
  - **根治暗色表单 BUG 与表面层级反转**：抽离 `--input-bg`、`--input-disabled-bg`、`--checkbox-border`、`--switch-track`、`--select-chevron` 语义令牌并移除高特异性暗色覆写，彻底修复暗色模式下复选框黑底白勾、滑动开关变灰蓝、禁用输入框无灰底、时区搜索黑块及 `--soft`/`--raised` 表面亮度层级反转问题；提升暗色主按钮悬停与亮色弱化文字对比度全达 WCAG AA；上移 `.account-scope` 与 `.messager-precheck-warn` 至共享样式消除移动端原生边框裸露。
  - **双端视觉层级、排版与交互细节优化**：桌面 KPI 卡片顶部彩条改用 `::before` 消除悬停闪断并对非零待核对/失败数字做语义强调；工作台表头吸顶、列宽均衡、右侧详情增柔和分隔线、激活账号卡「当前管理」高亮、停用模块柔和降噪、全局复选框与特定时段改为双列齐整排布；双端弹窗与抽屉统一锁定背景滚动且标题吸顶、底栏吸底，移动端抓手增加 `touch-action: none` 防手势打架、修正状态点间距与 16px 控件高度比例，并补齐全局数字 `tabular-nums` 等宽对齐。
- **防回归测试与公开截图同步**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_messager.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `V1200StabilityAndInteractionTests`（5 组核心回归单测）及双端暗色视觉层级、搜索防误清、脏草稿切换保护、预约倒计时、抽屉历史栈与证据来源标签等浏览器断言；全部 **542 项单元测试 + 52 项离线自检 + 7 套双端 GUI 浏览器回归验证** 100% 通过且零 JS 错误；同步更新 3 张经高清目视复核的匿名公开截图与 SHA-256 清单。

## 1.19.0 — 2027-01-02

- **签到核心稳定性与防重发深度增强**（`web_engine.py`、`core/runner.py`、`core/logic.py`、`core/locks.py`、`core/proxy.py`、`core/notifications.py`、`checkin.py`、`gui.py`）：
  - **输入框精准锚定与路由健壮性**：新增 `_locate_active_composer()` 按目标 `peer` 精确锚定 `.chat.active` 输入框并覆盖聚焦、草稿备份/恢复与残留清理；`send_text()` 打字前复核当前聚焦输入框所属 `data-peer-id` 防切群错发；`_read_composer_raw_text()` 返回 `False` 区分真实 DOM 读取异常与无 DOM 测试夹具，严禁读取异常触发二次补点发送按钮；`before_send()` 推迟至实际触发发送前；`@username` 解析仅在路由核验通过后写入缓存，所有 `location.hash` 跳转统一使用 `_set_hash(force=True)`；`_enter_topic()` 未配 ID 时支持滚动扫描首屏外话题；`open_chat()` 与 `_clear_engine_peer_state()` 完整重置按钮观测态；`close()` 超时主动终止残留浏览器进程；`is_logged_in()` 确认见到聊天内容后再删 `.session.applied.bak`。
  - **超时防误判、补查与状态保护**：`_track_sent_mid()` 超时仅对 `.is-error` 发送失败气泡标 `sent=False`，其余限制提示保守置 `uncertain=True` 严防重发；私聊/群聊快速回复确认、`_CLICK_BUTTON_JS` 与 `recover_sent_mids()` 补齐 `baseline_max_mid` 时钟偏移兜底，历史抓取过滤远早于 `cutoff - 3600` 的固定旧气泡；`_normalize_draft_cmp()` 剔除零宽字符，多步草稿告警改为拼接保留；`current_user_peer()` 遇确认弹窗时改点切换钮防误关弹窗；`HeadlessQrLoginSession` 防止晚到取消覆写 `completed` 并延长 2FA 回车等待防双提交。
  - **执行器、锁、代理、推送与控制面修复**：`core/runner.py` 刷新等待后 `boundary['max_mid']`、允许已点击 `button_mid` 在无 server mid 时继续只读补查、共用系统成功分享写入 `results`、账号冻结/异常兜底及 `recheck=True` 绝不擦除当日成功标记、`run_web_round()` 先成功载入状态再更新；`core/logic.py` 补全账号冻结熔断词与不可重试错误标记；`core/locks.py` 精准区分锁忙（`LockBusyError`）与权限/路径 IO 错误；`core/proxy.py` 改用 `add_unredirected_header` 保护代理凭据并严格遵守双栈连接上限；`core/notifications.py` 收紧代理回退状态码去除 `504`；`checkin.py --schedule` 任一子任务非预期崩溃即报错退出避免假活；`gui.py` 修复忙碌态绕过状态缓存、停用群不污染 `acc_last_error`、删号回滚清 UID 缓存、空 `scan_account` 扫描保守拦截及代理参数类型校验。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路修复**（`static/core.js`、`static/theme.js`、`static/messager.js`、`static/app.js`、`static/mobile.js`、`gui.html`、`mobile.html`）：
  - **双端交互闭环与并发防护**：`core.js` 新增 `promoteNotificationsPopover()` 防止打开弹窗/抽屉压住 Toast；`messager.js` 预约栏按活跃账号/清理态精准禁用操作按钮并新增 1 秒无刷新倒计时补丁 `patchReservationCountdowns()`；双端保存定时配置直接复用响应不再多余二次 GET、授权导入提交期间跳过轮询重建弹窗、切页/失焦强制复位输入法 `composing`、扫码 2FA 增加 `qrDismissedPwdErr` 防旧错重弹打断输入。
  - **移动端 `/m` 深度交互修补**：为底部抽屉引入 `sheetOpenSeq` / `closeSheetIf()` 杜绝异步回调误关新抽屉并清理冗余 `history.state`；下拉手势使用 `setPointerCapture` 且 `pointercancel` 仅复位不误关；`hashchange` 遵守活跃扫码与脏表单保护；软键盘检测移除 `window.screen.height` 回退修复分屏误判；顶栏草稿横幅过滤停用会话、概览联动按钮过滤未授权账号、确认抽屉风险按钮修复 `primary`/`danger` 类互斥、详情抽屉补全 `recheck_error` 与可信证据来源标签、活跃扫码拦截 `close-sheet` 且点击扫码即显加载/错态抽屉、发言槽位操作统一共享锁防并发冲突、`syncMobileSlotMeta()` 保护点击中按钮、账号错误拆分为独立错误条 `.m-row-error` 及系统日志按级别行着色。
- **全面移除网页动态效果并重构四级静态清晰视觉层级**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`static/liquid-glass.js`）：
  - **彻底零动效**：重写 `liquid-glass.js` 为零开销空导出兼容壳，移除全部 `@keyframes`、CSS `animation`、`transition`、`backdrop-filter`、SVG 实时折射滤镜、光标追光、悬停位移缩放与平滑滚动，实现零视觉干扰与最低 GPU/CPU 渲染开销。
  - **视觉层级与显示优化**：重构亮/暗双主题 L0 画布 → L1 工作区壳层 → L2 卡片面板 → L3 顶栏与浮层四级清晰边界体系；全面提升暗色辅助文字与亮色语义色对比度（全部满足 WCAG AA）；确立 Primary / Default / Ghost / Danger 四级明确按钮梯度；为桌面侧栏、工作台筛选、主题切换、移动端分段筛选与底部 4-Tab 栏重绘高对比度静态激活态；修复未定义 CSS 变量、移动端横幅悬停串色、吸顶顶栏圆角漏底与小屏搜索框触发 iOS 缩放等问题。
- **防回归测试与公开截图更新**（`tests/test_regressions.py`、`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_catalog.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `V1190StabilityAndAuditTests`（6 项后端与引擎稳定性回归单测）以及双端全页零动效（`animationName === 'none'`、`transitionDuration === '0s'`、`backdropFilter === 'none'`）与静态选中态清晰度浏览器断言；全部 **537 项单元测试 + 52 项离线自检 + 7 套双端 GUI 浏览器回归验证** 100% 通过且零 JS 错误；同步更新 3 张经高清目视复核的匿名公开截图与 SHA-256 清单。

## 1.18.0 — 2027-01-02

- **签到核心稳定性与防重发深度加固**（`web_engine.py`、`core/runner.py`、`core/locks.py`、`core/logic.py`、`core/proxy.py`、`core/notifications.py`、`core/timeutil.py`、`checkin.py`）：
  - **复合 Emoji 还原、精确路由与发前防双发**：新增统一 `_EXTRACT_COMPOSER_TEXT_JS` 还原 `<img alt>` Emoji 及换行，彻底修复含 Emoji 口令必败与纯 Emoji 残留误判双发；`_composer_text()` 与 `_last_out_mid()` 优先按目标会话锚定活跃 `.chat.active`；新增 `_set_hash(force=True)` 解决同值 `location.hash` NO-OP，重载后等待 SPA 外壳就绪再强推路由，`_open_via_folder()` 过滤活跃分组标签；`send_text()` 延长发前按钮等待、Enter 前自动收起 `/` 命令补全浮层且仅确认 `Ctrl+Enter` 插入换行时回退点击按钮，严防高负载慢网下双发；`send_image()` 与 `click_existing_button()` 补齐入口 `_dispatch_attempted` 重置与断网预检；`HeadlessQrLoginSession` 同步检测 `/z/` 漂移。
  - **超级群 ID 偏移、时钟漂移免疫与活跃群收敛**：新增 `_short_mid_int()` / `_expand_peer_mids()` 修复超级群 `2^32` 偏移导致关联回复与按钮失配，扩展 `_CLICK_BUTTON_JS` 6 源 `replyTo` 提取；`snapshot_incoming()` 采集基线 `max_mid`，使 `_has_new_outgoing_since()` 与 `watch_new_incoming()` 在客户端时钟偏快时按本轮消息 ID 锚定精准归属（同时严格拦截懒加载历史旧消息）；`_scroll_chat_bottom()` 统计 `auto_scroll_hits` 修复持续刷屏活跃群无法收敛超时；新增 `inspect_message_by_mid()` 补强固定按钮消息补查。
  - **锁冲突重试、崩溃自愈与熔断闭环**：`core/locks.py` 新增专用 `LockBusyError` 并将打开句柄纳入重试区间，`runner._launch_with_lock_retry()` 精准识别锁忙与中文冲突提示；`_execute_group_actions()` 每步归零 `_dispatch_attempted`，零发送阶段浏览器崩溃直接冒泡触发外层 2 次会话自愈重建，派发后遇冻结/掉线严守 `unconfirmed` 防重发；完整保留 `draft_warning` 于崩溃重建及同系统共享成员；`_recheck()` 允许 `sent=None` 且含 `sent_mids` 的动作安全补查并回填 `sent=True`，补查失败保留原错误并独立记录 `recheck_error`；`run_web_round()` 隔离审计写盘异常；`logic` 补入慢速模式/发送失败标记并自动熔断当日已冻结/未登录账号的补试与补查；`timeutil.date_for()` 与调度传入 `claimed_date` 修复 23:59:59 跨午夜日期错位；`proxy` 禁止域名/IP 不匹配证书降级免验并复核 Telegram 响应体，`notifications` 进一步收紧非握手 `SSLEOFError` 防重复微信推送。
- **后端控制面、群聊发言、升级与迁移缺陷修复**（`gui.py`、`core/messager.py`、`core/messager_schedule.py`、`core/updater.py`、`core/migration.py`、`core/config.py`、`core/messager_auth.py`、`app.py`）：
  - **控制面并发与来源校验修复**：修复 `/api/remote-access` `_verify_revision` 参数反传高危缺陷并补齐 `revision` 类型校验；归一化 Origin `:80` / `:443` 默认端口修复反代误判 403；补全 `/api/images/upload` 并发门禁、`/api/update/apply` 严格布尔参数校验与 `/api/cloud/export` 临时目录异常释放 `BOT['busy']`；补全 `messager_auth_revocation_url` 端口范围（`1–65535`）校验。
  - **群聊发言续发、待删合并与预约托管**：新增 `_resolve_same_round_window()` 修复多时段断点续发把当日已结束早段误滚次日与多时段乱序；`_save_state()` 跨进程合并 `pending_deletes` 保留更高重试进度与退避截止时间；整套方案预约启用时跳过子时段独立触发；`_send_batch()` 与 `_run_loop()` 5 处等待唤醒点补齐 `_sync_mutable_targets()` 及清空 `hard_stop_ts=None`；`cleanup_pending_deletes()` 兼容纯 TXT 语料方案。
  - **升级一致性、云迁移安全与 CLI 状态**：`core/updater.py` 持久化 `repo` 并在应用/定时检查时校验 `mode/target/repo` 一致性；`core/migration.py` 逐级拦截父目录 symlink 逃逸并在合并旧主机控制台字段前通过 `validate_config` 预检；`app.py --status` 优雅捕获损坏状态文件并统计待恢复草稿数。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路系统修复**（`static/app.js`、`static/mobile.js`、`static/workbench.js`、`static/views.js`、`static/messager.js`）：
  - **桌面端 `/` 锁屏竞态、输入法与表单闭环**：`lockWorkspaceDom()` 递增全量请求序号彻底杜绝在途慢响应覆写锁屏空态；统一 `actionLockKey()` 修复异步锁失效与停止按钮复活并挂起按钮加载流光；修复中文输入法 `composing` 期间工作台刷新丢失；新增首屏 `/api/status`/`/api/config`/`/api/messager` 错误重试卡不再误显 0 账号新手页；规则编辑器手输 `chat` 实时切换 `#load-topics` 与私聊形态；清理模式与发送完毕态隐藏无效「暂停」按钮且停止按钮绑定 `__cleanup__`；修复取消自动删除残留脏态、时间输入支持 `0930`/全角格式自动归一化、手机遥控延迟生效刷新二维码并展示新令牌复制，以及历史/统计/日志过期请求与自动跟随轮询防护。
  - **移动端 `/m` 手势、状态同步与防重发复核**：`lockMobileWorkspace()` 全面清敏并递增全量 `ReqSeq`；底部抽屉支持系统返回键（`popstate`）与顶部下拉手势关闭；详情抽屉与列表点击「立即签到」强制按最新状态复核防重发风险；日志下拉补齐 `CRITICAL`、去除行内字号覆盖并在切级失败时清理旧级日志；扫码轮询与 2FA 提交保留账号上下文；网络/更新卡片局部刷新防表单假死；补全所有发言写操作 `messagerReqSeq` 递增、状态横幅运行/告警/错误分态、方案卡子时段摘要、按横竖屏基准判定软键盘及首屏无状态守卫。
- **Apple Liquid Glass 3.0 光学材质与物理交互升维**（`static/design-tokens.css`、`static/liquid-glass.js`、`static/app.css`、`static/mobile.css`）：
  - **真实玻璃通透与零嵌套光学重构**：注册 `@property --lg-active` 实现平滑镜面追光呼吸过渡；重构亮/暗 L1–L3 通透度与单层锐利菲涅尔棱线（告别厚重白框与发雾）；双端顶栏与桌面粘性保存条正式启用 `#lg-refract-bar` 折射，解除移动端卡片双重模糊与底部栏水透镜双重 SVG 折射嵌套；收敛置换贴图倒角与 RGB 色散幅度，确保文字 100% 锐利。
  - **物理交互与性能精雕**：遵循 `Free at rest` 原则仅在透镜拖拽/弹簧滑行瞬间动态开启 `will-change: transform`，静止自动释放 GPU 合成层；为异步执行按钮注入 Merge 玻璃流光加载态，升级开关水滴按压态与移动端底栏越界拖拽橡皮筋拉伸形变；补齐 `html:has(dialog[open])` 滚动穿透锁、Toast 键盘/抽屉避让与横屏安全区适配。
- **防回归测试与公开截图同步**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `V1180StabilityAndInteractionTests`（5 组覆盖锁冲突、Emoji/超级群 ID/时钟漂移/刷屏收敛、崩溃重建/草稿保留/补查、通知/代理/熔断/GUI 门禁及发言续发/合并/升级/迁移）及双端浏览器交互/Liquid Glass 3.0 断言；全部 **531 项单元测试 + 52 项离线自检 + 7 套双端 GUI 浏览器回归验证** 100% 通过且零 JS 错误；同步刷新 3 张经高清目视复核的匿名公开截图与 SHA-256 清单。

## 1.17.0 — 2027-01-01

- **签到核心稳定性与防重发红线全面加固**（`web_engine.py`、`core/runner.py`、`core/state.py`、`core/scheduler.py`、`core/notifications.py`、`checkin.py`、`gui.py`）：
  - **严守防重发兜底红线**：`WebEngine.send_text()` 新增外层异常兜底，凡 `_dispatch_attempted` 已置位后遭遇 `TargetClosedError` 等未标注意外异常，一律包装为 `uncertain=True` 抛出；`core/runner.py` `_execute_group_actions()` 同步增补双保险，凡发前检查点已落盘或派发已尝试且非明确未发送（`sent is not False`）的未知异常强制记为 `unconfirmed` 待核对，彻底杜绝异常断连触发二次重发。
  - **发前离线阻断、导航自愈与冻结熔断**：`_wait_connection_ready()` 支持 `raise_on_offline=True`，文字发送与按钮点击前检测到断网超时直接按零发送失败退出，安全交由自动补试接管；`_navigate()` 同步等待就绪后优先重推 `location.hash` 并为 `page.reload()` 超时补充 `page.goto()` 回退；`_track_sent_mid()` 确认超时前优先检测账号冻结/禁言/限流弹窗避免将受限误标待核对；`send_text()` 全部等待轮询补齐 `_has_new_outgoing_since()`；`_execute_group_actions()` 捕获 `AccountFrozenError` / `LoginRequiredError` 保留 `partial_actions` 上抛，同账号立即熔断剩余会话并跳过 `pending` 二次补查（不覆写既有原错误，`record_last()` 保留 `detail` 回退）。
  - **调度全链路锁协调与防重复推送**：`gui.py` 与 `checkin.py` 定时调度将 `round.lock` 覆盖延续至自动补试与自动补查全程并感知更新锁；修复手动触发签到联动发言误传定时标记导致按 `stop_time` 拒发；`DailyScheduler` 连续异常休眠退避上限收敛至 30 秒防错过 60 秒触发窗；`core/notifications.py` 拦截已发出 POST 后的 `read timed out` / `IncompleteRead` / `RemoteDisconnected` 避免微信重复推送。
- **群聊发言、授权锁、历史检索与云端迁移缺陷修复**（`core/messager.py`、`core/messager_auth.py`、`core/messager_schedule.py`、`core/migration.py`、`core/diagnostics.py`、`app.py`、`gui.py`）：
  - **修复同进程锁自死锁与待删无限拉起风暴**：`MessagerAuthService` 实现 `_auth_file_lock()` 同进程重入复用且 `_persist_revocation_state_locked()` 按需加锁，根治 `import_tokens()` 持锁期间阻塞 5 秒的高危缺陷；`_normalize_pending_deletes()` 持久化 `deferred_attempts`，`_apply_delete_outcome()` 升级真正指数退避（15s→21600s）并为后台遗留清理设置重试上限，撤回循环实时礼让签到锁。
  - **发言调度、原子回滚与互斥闭环**：`MessagerService` 接入更新锁互斥，`apply_account_changes()` 写盘失败原子回滚 `messager.json` 与运行态，开机中断续发移至成功抢占 `messager-scheduler.lock` 回调后执行；`_send_batch()` 派发区未标注异常强制标 `uncertain=True` 防续发重发；`adjust_paused()` 移除死代码并全面校验后续窗口容量；`checkin_buffer_wait_seconds()` 在当日签到为 `failed`/`interrupted` 终态时即时解除 30 分钟保护期；修复 `_build_corpus_sig()` 行数读取与 `resolve_task_stop_dt()` 边界对齐。
  - **历史反解筛选、配置互斥与迁移体检**：`gui.py` 读取历史 CSV 时反解防注入前导 `'`（保留落盘安全并修复 `@`/`-` 开头账号与群名筛选失配）并对 `/api/history` 页码做越界收敛；全量配置保存统一使用 `config.lock` 互斥且 `/api/remote-access` 支持 `revision` 校验；`core/migration.py` 与 `core/diagnostics.py` 同步适配巡检 `auto_update.proxy` 死回环、合并 `gui_host` 前校验令牌并清理覆盖导入后的孤儿发言方案；`app.py` 锁扫描跳过 `messager-corpus.lock`。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路系统修复**（`static/app.js`、`static/mobile.js`、`static/workbench.js`、`static/automation.js`、`static/messager.js`）：
  - **移动端 `/m` 关键崩溃与体验修复**：补齐 `mobile.js` 缺失的 `MESSAGER_DEFAULT_REST_MIN` / `MESSAGER_DEFAULT_REST_MAX` 导入（修复单批方案快捷编辑保存 `ReferenceError`），实时联动批间休息启用与校验并统一每分钟上限默认值 `5`；修复总览页 `upcoming_reservations` 回退路径；补齐发言运行时/预约区指针与选区延迟重绘保护、首屏 403/断网重试卡片、切回系统 Tab 自动刷新日志、扫码抽屉拦截 `cancel` 防 Android 返回键误掐断，以及软键盘弹出自动收起底部悬浮导航栏。
  - **桌面端 `/` 表单、轮询与并发锁闭环**：规则编辑器修改 `chat` 再还原自动恢复原论坛话题与 `topic_id`；`messagerRunsSig()` 补齐日志字段与摘要签名；补全发言运行时/预约/预检区延迟补绘与焦点保护；授权栏与检查按钮统一对齐 `busy || scanning`；工作台跨页启动预设不再被群聊页草稿阻断；开启远程监听提交期间暂停轮询防 401 误锁屏并兼容默认端口；云端自检改为局部刷新并统一按钮文案；日志关闭自动跟随后刷新保留原滚动位置；切换账号自动清理无关共用系统筛选。
- **Apple Liquid Glass 2.2 光学质感升维与物理交互修复**（`static/liquid-glass.js`、`static/design-tokens.css`、`static/app.css`、`static/mobile.css`）：
  - **修复物理交互缺陷**：修复水透镜拖拽释放后残留 300ms 点击抑制误吞紧接点击与右键误按压问题；升级支持全轨道任意非禁用按钮自由拖拽、动态 `maxX`、横向溢出自动让位原生滚动及多行折行 2D 欧氏距离匹配；补全非标准按钮按压态排除彻底消除 KPI 卡片/导航/筛选按钮按下爆出方框阴影的缺陷；移除 `.metric-card::before` 覆层改为背景层高光根治悬停数字发雾。
  - **重构真实光学折射与层次**：置换图边缘 1px 强制保持中性灰安全边消除边缘暗边；修正 `.lg-lens`、`.picker-popover` 与 `.m-tabbar` 为「先轻磨砂后折射再提亮」光学管线，显著增强液态玻璃边缘弯折与色散通透感；收敛全宽顶栏、大弹窗与 Toast 的拉伸置换为高纯通透多层磨砂 + 顶部镜面高光冠与双色菲涅尔棱边，深化日/夜双主题空间层次与文字清晰度。
- **防回归测试与公开截图同步**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `V1170StabilityAndInteractionTests`（4 组后端/引擎防重发与稳定性单测）及双端浏览器交互/Liquid Glass 防回归断言；全部 **526 项单元测试 + 52 项离线自检 + 7 套双端 GUI 浏览器回归验证** 100% 通过且零 JS 错误；同步刷新 3 张经目视复核的匿名公开截图与 SHA-256 清单。

## 1.16.1 — 2026-12-31

- **签到核心缺陷修复与稳定性增强**（`web_engine.py`、`core/logic.py`、`core/runner.py`、`checkin.py`）：
  - **修复重载切回 Web K 失效与漂移判定**：修复 `WebEngine._navigate()` 页面 `reload()` 后漂移到 `/a/`、`/z/` 时调用不存在的 `_goto_telegram()` 导致切回被静默吞掉的缺陷，统一改为调用 `ensure_web_k()`；加固 `ensure_web_k()` 在 `page.goto()` 失败时返回 `False` 并记录告警，防止提前锁死纠偏标志。
  - **增强网络重连感知、上传确认与冷启动就绪**：新增 `_wait_connection_ready()` 在文字发送、图片上传与按钮点击前轻量检测 `navigator.onLine` 与 Telegram 重连/同步态并短暂等待就绪；将 `_track_sent_mid()` 升级为可配置确认窗口（文字 15 秒、图片上传 25 秒、预览隐藏等待 6 秒），大幅降低高延迟代理或大图上传的假未确认率；`is_logged_in()` 在持有本地凭证但聊天列表尚未同步时宽容续等列表落地，减少首轮导航被迫整页重载。
  - **防重发与单账号/二次补查闭环**：`click_existing_button()` 在触发点击前同步置位 `_dispatch_attempted = True`；`send_text()` 对比输入框残留统一使用 `_normalize_msg_text()`；修复 `collect_recheck_targets()` 与 `collect_unsent_retry_targets()` 忽略显式指定单账号（`only`）已停用账号的问题；为 `core/runner.py` 同轮二次补查（`pending`）补齐浏览器崩溃自动重建只读重查能力；为 `checkin.py` 自动补试与自动补查冷却等待同步更新 `ACTIVITY` 实时阶段提示。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路修复**（`static/app.js`、`static/mobile.js`、`static/app.css`、`static/mobile.css`）：
  - **桌面端工作台与表单体验**：修复规则编辑器 `chat` 输入框按回车提交被失焦话题扫描抢跑拦截的问题；初始化规则编辑器 `advancedOpen` 时同步纳入已有高级字段，杜绝清空字段重绘后意外折叠；群聊发言页手输群 ID 失焦增加已登录与忙碌预检，避免未就绪盲扫弹错；无未保存修改时点击「重新载入」直接重载最新配置，不再误弹放弃草稿确认框；支持工作台任务表整行点击直接切换右侧会话详情；延长无头扫码切桌面窗口扫码的释放等待预算并给出进度提示；统一取消更新 `not_running` 文案。
  - **移动端 `/m` 交互闭环**：修复签到页 `.m-row-card[data-chat-key]` 点击空白/标题区域按压有物理回弹却不打开详情抽屉的缺陷，点击卡片主体即直达会话详情；修复移动端取消更新错误读取 `res.code` 而非 `res.reason` 导致未识别无活跃下载分支的问题；方案快捷编辑单批任务免校验批间休息并将每分钟上限默认值统一为 5。
- **Apple Liquid Glass 2.1 光学材质与动效精修**（`static/liquid-glass.js`、`static/design-tokens.css`、`static/app.css`、`static/mobile.css`）：
  - 新增吸顶导航栏专属轻量折射滤镜 `#lg-refract-bar`，与 `#lg-refract-pill` / `#lg-refract-rim` 构成三档物理厚度真玻璃色散体系；优化阻尼弹簧参数并在水透镜滑行与拖拽瞬间动态偏转菲涅尔折射角 `--lg-angle`。
  - 为桌面顶栏补齐指针动态镜面高光，升级卡片顶部弧面镜面反光（Specular Crown）、双端多光源光标反射、时间/时区弹窗展开微动效、任务表整行悬停与选中折射槽，以及移动端卡片可点击态与悬浮玻璃底栏立体阴影。
- **回归测试与验证**（`tests/test_browser_engine.py`、`tests/browser_ui.py`、`tests/browser_mobile.py`）：
  - 新增 6 项后端/引擎稳定性单测与双端浏览器交互防回归断言；全部 **522 项单元测试 + 52 项离线自检 + 7 套双端 GUI 浏览器回归测试** 100% 通过且零 JS 错误。

## 1.16.0 — 2026-12-29

- **签到核心稳定性增强与引擎/执行器缺陷修复**（`web_engine.py`、`core/runner.py`、`core/notifications.py`）：
  - **跨群状态零污染与页签探活**：`WebEngine.open_chat()` 入口及 `core/runner.py` `_clear_engine_peer_state()` 统一归零 `_dispatch_attempted`、`_expected_peer` 与 `_last_actual_peer`，彻底消除跨群切换、不可补查分支及外层异常兜底误沿用前一群目标身份与发送标记的问题；新增 `is_page_alive()` 探活辅助。
  - **严格零发送前自愈与完整性校验**：`_navigate()` 页面 `reload()` 后自动纠偏 `/a/`、`/z/` 路由漂移、检测真实登录退回快速抛出 `LoginRequiredError`，并为普通群与话题群统一恢复 `location.hash = target_ref`；`send_text()` 在零发送阶段通过独立 `_read_composer_dom_text()` 核验输入完整性，不完整时清浮层重填一次，仍异常则清空残留并安全中止，杜绝发送残缺口令；`click_button()` / `click_existing_button()` 点击前主动清理瞬态菜单遮挡。
  - **短慢速自适应等待与浏览器崩溃重建**：`_assert_pre_send_unrestricted()` 在限制异常附带结构化 `restriction` 元数据；`core/runner.py` 对严格零发送前遭遇的短慢速冷却（`1–30s`）自动等待冷却并重校准时间边界后补发 1 次（超过 30 秒快速失败）；每账号新增至多 2 次浏览器崩溃自愈重建预算（仅作用于每群开始前页签失效、零发送前未发崩溃及只读补查模式，严守绝不对已发或状态不明群重发红线）；补齐批跑、补查与只读体检的掉线/冻结熔断，以及 `core/notifications.py` 对账号冻结与慢速模式的可读摘要。
- **桌面端 `/` 与移动端 `/m` 全链路交互缺陷修复**（`static/core.js`、`static/views.js`、`static/app.js`、`static/mobile.js`、`static/liquid-glass.js`）：
  - **全局 401 锁屏闭环**：`core.js` 新增 `setUnauthorizedHandler()`，统一覆盖 `api()`、`download()`、`uploadFile()`、语料上传与 `hydrateAuthImages()` 全部 401 路径；桌面端 `render()` 增加 `state.authBlockedMsg && !state.status` 总守卫并在只读页加载 `catch` 中排除 401，根治首屏、切页或表单提交 401 后锁屏界面被重绘冲掉的问题。
  - **桌面端导航、弹窗与表单健壮性**：修复 `navigate()` 在 `history`/`stats`/`logs` 首次加载失败被强制回滚弹回上一页的问题，改为留在目标页展示清晰报错与「重新加载」按钮；修复群聊启动弹窗勾选 `#messager-save-before-start` 失焦；为桌面端预约表单前置补齐每日定时签到 ±30 分钟避让预检（先校验再保存预设）；完善发言按钮 `inFlightActions` 与活跃账号解锁判定、`flushDeferredUiUpdates()` 避开提交中表单防吞提交，以及配置/定时保存 409 `revision_conflict` 重载提示。
  - **移动端 `/m` 与拖拽透镜修复**：修复移动端单槽编辑保护期 `syncMobileSlotMeta()` 漏同步状态徽章与操作栏、`flushDeferredMobileRender()` 避开提交中表单及日志页加载失败报错兜底；修复 `liquid-glass.js` 水透镜横向拖拽释放触发 `hoverBtn.click()` 与原生 `click` 冲突的问题（300ms 捕获抑制器 + 合成点击放行）。
- **Apple Liquid Glass 光学视觉与交互动效精修**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`）：
  - 深化日/夜双主题 L0 冰川极光光场与午夜靛蓝底色（`#060a16`），升级 `.lg-lens` 顶部反光冠与滑行/拖拽动态亮棱，优化暗色滑动开关轨道对比度；为 `.status-badge` / `.tag` 注入 Flow 通透微光胶囊质感，升级 `.toast` 悬浮玻璃圆角与发光语义条；增强桌面侧栏激活微发光、KPI 图标悬停微放大、运行态行冰蓝流光光棱与悬浮批量条，为移动端 `.m-kpi` 增补柔和语义角晕微光并升级底部 `#m-tabbar` 悬浮玻璃岛层次感。
- **防回归测试、发版矩阵与公开截图更新**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_messager.py`、`tests/browser_mobile.py`、`tests/test_distribution.py`、`.github/workflows/build.yml`、`tools/build_portable.py`、`tools/fetch_builds.py`、`tools/publish_release.py`、`docs/assets/`）：
  - 新增 `V1160StabilityAndInteractionTests`（3 组后端/引擎回归用例）及双端浏览器端到端防回归断言；全部 **516 项单元测试 + 52 项离线自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张经高清目视审阅的匿名公开截图与 SHA-256 清单。
  - **发版构建矩阵精简**：自本版本起 GitHub Actions 与 Release 仅构建并发布 **Windows x64 独立发行包**与完整发行源码包，不再构建 Linux / macOS 预编译平台包（Linux / macOS 可通过源码方式运行）。

## 1.15.0 — 2026-12-29

- **后端控制面、升级迁移与维护工具深度修复**（`gui.py`、`core/messager.py`、`core/updater.py`、`core/migration.py`、`deploy/install-cloud.sh`、`tools/maintenance.py`、`tools/verify_gui.py`、`tools/fetch_builds.py`、`tools/publish_release.py`）：
  - **并发版本冲突精准状态码**：`gui.py` 新增 `RevisionConflictError` 与全局 409 错误处理器，配置冲突统一返回 HTTP 409 与稳定错误码 `code: "revision_conflict"`，双端前端不再仅依赖中文文案匹配。
  - **发言摘要与升级状态加固**：`core/messager.py` 的 `summary()` 补齐 `rest_min_seconds` / `rest_max_seconds`、`auth_sig` 与 `corpus_sig`；`core/updater.py` 剥离 `cached_mode`/`cached_target` 瞬态键，304 路径保留 `mode`/`target`，失败退避复用统一逻辑并按需清理延迟替换标记，软链清理与回滚更安全，Windows 延迟替换脚本补齐 `python|pythonw` 匹配、将 `VERSION` 校验前移至依赖安装前并隔离状态写盘异常，`AutoUpdateScheduler.tick` 安全解析非法间隔配置。
  - **迁移、部署与发版工具修复**：`core/migration.py` 对 `localhost` 探活兼容 IPv4/IPv6 双栈、对齐并发内存阈值（`<=2600MB`→1、`<=4096MB`→2）、导入锁按 `casefold()` 去重防 Windows 同进程死锁并同步备份 `messager-license.json.bak`/`schedule-state.json.bak`；`deploy/install-cloud.sh` 修复含空格路径、回滚 env/unit 备份、防 `--bundle` 自拷贝误删与探活重试；`tools/maintenance.py` 扫全量运行锁、去重 `build/` 内部并兼容 UTF-8 BOM `VERSION`；`tools/verify_gui.py` 结束释放日志句柄；`tools/fetch_builds.py` 精选含完整五平台未过期产物的最新成功 CI 运行；`tools/publish_release.py` 兼容 HTTPS/SSH 远端并改为流式 SHA-256 哈希。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路系统性修复**（`static/core.js`、`static/workbench.js`、`static/views.js`、`static/messager.js`、`static/app.js`、`static/mobile.js`、`mobile.html`）：
  - **安全锁屏与口径对齐**：双端 401 与退出令牌统一调用 `lockWorkspaceDom()` / `lockMobileWorkspace()` 彻底清空内存敏感态、认证图片 Blob 缓存与 QR 轮询，渲染「工作台已锁定」空态（免令牌环境下用户主动切页可安全重探恢复）；桌面工作台点击顶部 4 张 KPI 卡片筛选排除已停用会话，列表行数与 KPI 计数严格 1:1 对齐；移动端区分 401 锁屏与 403 来源受限横幅；`core.js` 补全 `button_only` 动作推导与 `err.code` 透传；`views.js` 消除共用系统主群双 `<option selected>`。
  - **指针/选区保护、表单与并发闭环**：桌面端修复远程监听重启误报更新错、轮询保护 `<select>` 聚焦与选择器弹窗、`flushDeferredUiUpdates()` 补全延迟重绘、`choose-one` 同步编辑器表单字段再局部刷新话题区、`chat` 失焦跳过未保存账号与忙碌态、跨页启动预设先拉最新 `/api/messager`、启动弹窗勾选保存实时联动 ETA、保留 `auto_update.repo` 与导入保留本机运维字段、间隔留空不产生反向区间、`inFlightActions` 细粒度解锁及 `hashchange` 带 `#token=` 补拉全页数据。
  - **移动端 `/m` 全链路补齐**：引入 `messagerReqSeq` 防 `/api/messager` 乱序覆盖；同系统阻断行接入防重发风险校验并在详情与确认抽屉均展示提示；单槽位运行卡去重重复按钮并在 `cleanup_mode`/`sending_finished` 隐藏暂停按钮；完善 `computeStatusSig` / `mobileMessagerSummarySig` 签名字段、QR 扫码防遮罩误关与状态复位、启动/编辑/预约抽屉联动校验（含每日签到 30 分钟避让与工作日/周末/每天快捷按钮）、`visualViewport` 软键盘高度适配与 `interactive-widget=resizes-content`。
- **Apple Liquid Glass 2.0 深度视觉与物理交互升级**（`static/liquid-glass.js`、`static/design-tokens.css`、`static/app.css`、`static/mobile.css`）：
  - **真实无色偏光学折射与零发雾层次**：重构 `#lg-refract-pill` 与 `#lg-refract-rim` SVG 折射滤镜（Chromium 专属启用，改用 `feComposite operator="arithmetic"` + Alpha=1 通道矩阵 + `SourceAlpha` 裁切合成，根治预乘绿偏与 `feBlend` Alpha 膨胀泛白）；将玻璃表面高光改为容器背景层合成 `--glass-specular-bg` 彻底消除盖字发雾；梳理 L0→L3 空间通透阶梯，移除 `.main-shell` 嵌套模糊与普通按钮冗余滤镜，全面替换暗色主题硬编码浅白边并提升日间侧栏可读性。
  - **物理水透镜与细腻微交互**：升级阻尼弹簧引擎与 `ResizeObserver` / 字体加载重对齐，新增横向跟手拖拽水透镜切换（支持 `/m` 底部 `#m-tabbar`、`.m-seg`、`.theme-switch` 与桌面 `.filters`，含 8px 触发阈值与橡皮筋边界阻尼）；运行态横幅注入克制 Merge 流动光带；优化移动端 16px 输入字号防 iOS 缩放、内部滚动清光斑、右键防按压粘连及触屏滑动即时清光斑。
- **防回归测试与公开截图同步**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `test_v1150_backend_tools_and_api_regressions` 及双端浏览器防回归断言（同时彻底消除 `browser_mobile.py` 轮询竞态）；全部 **513 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张经高清目视审阅的匿名公开截图与 SHA-256 清单。

## 1.14.5 — 2026-12-27

- **后端调度、重命名同步、升级回滚与 CLI 状态口径修复**（`core/messager.py`、`core/updater.py`、`app.py`）：
  - **账号重命名主态同步**：修复 `MessagerService.rename_account()` 修改运行槽账号名后未调用 `_sync_primary_state_locked()` 导致主态汇总视图滞后的问题。
  - **非末段硬停止配额保护**：修复 `MessagerService._run_loop()` 在非末段命中 `hard_stop_ts` 或运行中授权终止提前退出时仍执行未发配额扣减、错误缩减 `total_count` 的问题。
  - **Windows 延迟替换回滚加固**：改进 `core/updater.py` `_build_windows_swap_ps1` 回滚分支，优先使用 `[System.IO.File]::Replace` 原子恢复，仅在降级移动时确保先创建 `$trashDir` 再移出占用目标，防止目录不存在导致回滚失败。
  - **CLI `--status` 统计口径对齐**：修复 `app.py --status` 统计 `groups_total` 与 `today_counts` 时未排除已停用账号与已停用群的问题，与工作台 `/api/status` 及双端界面口径一致，并新增 `disabled_groups` 字段。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路缺陷修复**（`static/app.js`、`static/messager.js`、`static/mobile.js`、`static/liquid-glass.js`）：
  - **工作台、账号管理与群聊发言联动修复**：`syncExecutionButtons()` 对 `run-account` 补全 `enabled === false` 校验，修复已停用账号「账号签到」按钮在刷新与轮询后被错误解锁的缺陷；删除账号时若存在未保存定时草稿，自动同步剔除已删账号并同步后端自动关闭的 `schedule.enabled`；群聊发言启动确认弹窗支持勾选/取消 `#messager-ignore-windows` 时实时刷新计划摘要、预计完成时间及全过期子时段下的按钮禁用与本地告警；`messagerView`、`syncMessagerPrecheck` 与 `syncOverviewMessager` 全面接入服务端时间戳增量实时时钟。
  - **移动端 `/m` 并发门禁与路由修复**：拆分 `systemView()` 的 `checkinBusy` 与 `serviceBusy`，修复群聊发言运行期间「保存设置」被误禁用而仅需约束重启/更新按钮的问题；拆分 `MOBILE_UPDATE_ONLY_ACTIONS`，修复后台更新状态导致普通业务动作解锁时被误锁死；修复输入框聚焦态跨 Tab `hashchange` 路由跳转停留在旧页的问题；对齐移动端启动抽屉存在立即配额时的全过期判定与初始 ETA。
  - **光学交互引擎修复**：修复 `static/liquid-glass.js` 中 `manage-account` 按钮子元素点击未命中 `closest()` 导致卡片按压反馈缺失，并升级为 `activeGlowTargets` 双层高光追踪，消除指针在玻璃卡片与内部按钮之间移动时外层高光闪灭竞争。
- **Apple Liquid Glass 控件与双端空间视觉深化**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`）：
  - 全站原生复选框与单选框全面升级为 Apple Liquid Glass 连续曲率 Squircle 水晶复选框与水晶单选框（保留原生 `<input>` 语义、自定义不确定态与选中态蓝水晶折射高光、深浅双主题适配、键盘焦点环及 `prefers-reduced-motion` 降级）。
  - 深化弹窗 `dialog` 与移动端 Bottom Sheet 通透磨砂玻璃与顶部镜面冠、工作台 `.topbar` 顶部反光冠、KPI `.metric-icon` 水滴透镜与语义光晕、`.completion-track` 玻璃光泽槽、表格选中行渐变折射高亮、`.pipeline-step` 序号水晶徽标与 `.status-badge`/`.tag` 微顶光棱；移除 `.m-seg` 横向滚动容器的绝对伪元素避免滚动裁切。
- **防回归测试与公开截图更新**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_messager.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `test_v1145_messager_rename_hardstop_updater_rollback_and_cli_status` 及双端浏览器防回归用例，全部 **512 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张视觉审阅后的匿名公开截图与 SHA-256 清单。

## 1.14.4 — 2026-12-26

- **后端调度与状态合并缺陷修复**（`core/messager.py`、`gui.py`）：
  - **跨进程状态合并修复**：修复 `MessagerService._save_state()` 中误写未定义常量 `RECENT_HISTORY_PER_TARGET` 引发 `NameError` 被静默捕获、导致后续外部进程 `task_cursors`、每分钟限速滑窗 `recent_send_timestamps` 与 `daily_runs` 合并提前中断的问题，统一修正为 `MAX_RECENT_TEXTS`。
  - **预约方案忙碌排队崩溃修复**：修复 `MessagerService.scheduler_tick()` Pass 1 在带 `stop_time` 的整套预约方案因账号或系统忙碌入队时调用未定义函数 `resolve_stop_deadline` 抛出 `NameError` 崩溃调度循环的问题，统一修正为 `resolve_task_stop_dt(...)`。
  - **工作台状态统计口径对齐**：修复 `gui.py` 的 `/api/status` 账号汇总 `done` / `total` 仍统计已停用群的问题，统一仅计入 `enabled=True` 的活跃群，与工作台顶部 KPI 卡及移动端口径完全一致。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路缺陷修复**（`static/app.js`、`static/workbench.js`、`static/views.js`、`static/mobile.js`）：
  - **消除假脏态与草稿账号删不掉死锁**：扩展 `canonicalCfgSnapshot()` 归一化默认 `web_browser_channel`、`reply_mode`、`web_headless`、`reply_second_pass`、`skip_proxy_preflight`、`low_resource_mode`、关键词列表与延迟区间，根除全局设置改完改回误判未保存草稿；支持直接删除尚未保存到磁盘的新建草稿账号（`confirm-delete-draft-account`），不再死锁要求先保存。
  - **导航防悬空弹窗、历史翻页与禁用态闭环**：桌面端 `navigate()` 切页前自动关闭打开的 `#chooser`/`#modal` 并安全终止活跃扫码会话，移动端 `hashchange` 切换 Tab 时同步关闭悬空底部抽屉（保留同 Tab 草稿编辑）；执行记录页翻页前自动读取 `#history-filters` 并在筛选变更时从第 1 页重新查询；拆分 `updateOnlyActions`，避免后台检查/下载更新期间错误锁死「保存配置」「测试代理」等普通业务按钮；工作台全选框禁用并跳过已停用行，账号卡片对已停用账号同步禁用「账号签到」；双端发言页面实时推进 `nowMs` 与服务端时钟增量。
- **Apple Liquid Glass 按钮体系与光学质感精修**（`static/design-tokens.css`、`static/app.css`、`static/liquid-glass.js`）：
  - 全站按钮由过圆大药丸升级为 Apple 连续曲率 Squircle（`10px` / `8.5px`，图标按钮保持圆形 `999px`），将 `.tag` 调整为紧凑无阴影 `6px` 信息徽标、`.status-badge` 保持扁平细胶囊，彻底区分操作按钮与状态标签。
  - 全面重构四级液态玻璃按钮光学表面（Clear Glass 顶部弧面高光 + 冷蓝底棱、Primary Tinted Apple Blue 蓝水晶渐变与焦散影、Danger Tinted Crimson 宝石红透光玻璃、Subtle Ghost 清晰深墨高对比玻璃彻底摆脱发灰禁用观感），接入悬停态轻量 Squircle 边缘折射滤镜 `#lg-refract-btn`（静止 100% 锐利零脏边）。
  - 修复工作台操作列（扩宽至 `204px` 改为单行右对齐水平排版，移除旧覆写底色）与右侧详情栏 2 列规整按钮网格，轻量化工作台底部状态条快捷按钮。
- **防回归测试与公开截图更新**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_catalog.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `test_v1144_messager_state_merge_schedule_stop_and_status_counts` 及双端浏览器防回归用例，消除移动端测试保存方案异步竞态；全部 **511 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张视觉审阅后的匿名公开截图与 SHA-256 清单。

## 1.14.3 — 2026-12-26

- **后端控制面、调度引擎、授权语料与更新迁移深度修复**（`core/messager.py`、`core/messager_schedule.py`、`core/messager_auth.py`、`core/messager_corpus.py`、`core/updater.py`、`core/migration.py`、`gui.py`）：
  - **发言调度与并发收尾修复**：`estimate_scheme_completion(..., roll_ended_windows=False)` 跳过已结束子时段不再累加过期耗时；`compute_upcoming_reservations()` 对已认领的单次子时段正确置 `expired=True, active_now=False`；`scheduler_tick` 对冲突 `join_checkin` 衍生子时段执行 30 分钟签到保护窗过滤，并对排队子时段与设最晚停止点的方案预约记录 `_expires_at_ts` 过期阈值；`start()` 校验 `scheduled_anchor` 防止过期跨午夜窗口顺延 24 小时，`continue_unfinished(..., auto_resume=True)` 放宽跨午夜多段未来窗判断；`enqueue_checkin_tasks` 仅在真实签到触发时放行保护窗；`pause()` 全局暂停跳过 `sending_finished=True` 槽位，`sending_finished` 收尾清空 `pause_requested` 并为撤回收尾循环与 `not_in_view`/`deferred_retry` 补齐递增计数与上限防死循环；`_sync_primary_state_locked` 补齐 `auto_resume_blocked`/`sending_finished`，`reload_from_disk()` 清空内存排队、墓碑与语料缓存，`_save_state()` 完善外部进程运行槽、`_owned_pd_sigs`、`recent_sent_texts` 与 `task_cursors` 合并。
  - **授权、语料、更新与迁移加固**：`core/messager_auth.py` 时钟回拨直接采信 `max_seen` 不再倒退宽限秒，`.session.json` 出现多账号 `ambiguous` 提前返回不穿透旧 LevelDB，`get_status_summary()` 核验登录证据准确统计 `logged_in`；`core/messager_corpus.py` 返回深拷贝防外部污染缓存，写入/重命名/删除接入跨进程 `messager-corpus.lock` 文件锁并在失败时原子回滚；`core/updater.py` 校验 `cached_mode`/`cached_target` 根治跨平台 304 ETag 缓存中毒，`_default_download` 对 502/503/504 与代理 407 关闭响应并切换候选通道，升级 `_install_staging_files` 与延迟替换 PowerShell 脚本抗锁回滚；`core/migration.py` 拒绝已有真实 Profile 时静默回退旧 `.session.applied.bak`，导入前按排序统一持锁并在覆写状态/授权/调度文件时同步 `.bak`，异步打包临时 zip 增加随机后缀防覆盖。
  - **控制面 API 闭环**：`gui.py` 的 `/api/status` 补齐 `automation.only_on_issues` 与 `sendkey_configured`；`/api/messager/tasks`、`/api/messager/presets/rename`、`/api/messager/reserve`、`/api/messager/clear_deletes` 补齐锁与重启/升级/导出并发门禁；`/api/messager/run_checkin_linked` 显式传 `scheduled_run=False`；`/api/update/apply` 同步分支修正返回值判断；`/api/cloud/import` 成功后失效调度与通知缓存。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路修复**（`static/core.js`、`static/workbench.js`、`static/messager.js`、`static/app.js`、`static/mobile.js`）：
  - **全站统计、认证与 1 秒原地倒计时**：`core.js` 为 401 错统一附带 `err.status = 401`；修复桌面工作台顶部 4 张 KPI 卡片统计口径（停用会话不计入 `已完成` 分子，杜绝确认率 > 100%）；新增 `patchMessagerCountdowns()`，桌面端与移动端 1 秒定时器仅原地更新 `.messager-phase-line` / `.messager-retry-banner`，不再每秒重建整张运行卡片 DOM；修复双端暂停调参关闭自动撤回后下发非法 `delete_after_seconds` 触发 400、以及已保存方案初次载入 `show_browser` 误判脏态问题。
  - **桌面端 `/` 交互加固**：`logout-token` 与 401 清空内存敏感态、关弹窗并展示带「输入令牌」入口的顶部锁定横幅，首屏锁定跳过 `loadMessager()`，令牌失败透传真实报错；授权操作递增 `reqSeq.messager` 防慢 GET 回滚且输入清错；更新应用增加 `applyReqInFlight` 防止轮询误清进度；规则编辑器 `chat` 失焦失败时同步清理旧论坛话题 UI；`confirm-start-messager` 局部保存后启动失败同步更新表单状态；点击锁释放按调参校验函数恢复按钮真实禁用态。
  - **移动端 `/m` 交互全面补齐**：精简 `computeStructSig` 高频字段，发言页轮询优先局部刷新授权/运行/预约区；401 清空敏感态并暂停自动重弹，403 防刷屏提示；只读体检追踪 `pendingProbeJobId` 并在抽屉打开时暂存结果待关闭后自动展示；重连超时清理假死进度并弹提示，升级后无脏稿自动重载；顶部横幅补齐 `draft_warning` 告警、推送失败告警、并行风控提示与 `cancelling` 禁用态；系统页对齐 `only_on_issues`/`sendkey_configured`、保留日志滚动位置、修复加载态与重连期检查更新按钮禁用；2FA 报错滚入视口并输入清错，启动弹窗对齐实时服务端时钟与全过期时段联动防护，补充 `beforeunload` 离开提醒与重连期快速退避。
- **Apple Liquid Glass 按钮体系彻底重构与双主题空间质感升级**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`static/liquid-glass.js`）：
  - 彻底重塑全站五级液态玻璃胶囊按钮体系（主按钮 Apple Tinted Liquid Glass 柔和纵深渐变与彩色焦散底影、次级按钮 Clear Frosted Glass 清晰半透明边界与立体底影、幽灵按钮 Subtle Floating Glass 轻雾微玻璃胶囊、危险按钮 Tinted Crimson Glass 红宝石微染色玻璃、统一小按钮与图标按钮曲率尺寸），彻底消除主按钮横切果冻断层、日间次级按钮发虚糊白及夜间刺眼硬白框问题。
  - 为全部操作按钮接入动态 1px 菲涅尔光棱 `::before`、指针动态镜面反射追光 `::after`、`backdrop-filter` 折射与阻尼弹簧按压反馈（保持静止零 rAF 消耗并完整兼容 `.row-run button` 计算底色契约与账号卡片整卡点击热区）；精调日间冰川极光光场与夜间黑曜水晶层次感。
- **防回归测试与公开截图更新**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_messager.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `test_v1143_backend_audit_regressions`（7 组后端防回归断言）及桌面端、群聊发言、移动端交互回归测试，全部 **510 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张视觉审阅后的匿名公开截图与 SHA-256 清单。

## 1.14.2 — 2026-12-26

- **后端控制面、通知归属与跨进程状态合并修复**（`gui.py`、`core/notifications.py`、`core/messager.py`）：
  - 移除 `gui.py` 中重复定义的 `_invalidate_state_cache()`，消除维护隐患。
  - 修复 `core/notifications.py` 在判定微信汇总候选反馈时漏传群专属成功/失败判定词（`_group`），避免群定制词场景漏报归属待确认提示。
  - 修复 `core/messager.py` 的 `_save_state()` 在本进程尚未落盘但磁盘已有外部状态文件时跳过跨进程合并覆盖待删队列与账本的隐患。
- **桌面端 `/` 与移动端 `/m` 全链路交互修复**（`static/views.js`、`static/messager.js`、`static/app.js`、`static/mobile.js`、`static/mobile.css`）：
  - **工作台与规则配置**：对齐右侧详情栏与表格行的补查按钮条件；修复修改会话 ID 失焦直点提交或发言操作按钮时抢跑 `/api/topics` 扫描；批量加群提前本地预检动作、归一化默认 `reply_wait_seconds === 6` 消除误判脏态、保存配置同步定时范围基准，并在异步传图返回时校验动作仍有效。
  - **群聊发言与手机遥控**：批量上传语料 `.txt` 期间即时禁用上传与选择控件；授权弹窗刷新保留输入光标选区并加防连点锁；桌面端与移动端预约表单补齐 `stop_time` 本地预检；优化低配预设收起选择器、遥控延迟重启原地反馈与未保存临时启动说明。
  - **移动端 `/m` 体验补齐**：启动已过子时段方案增加警示并默认勾选忽略已过子时段；补全暂停/续发摘要签名与远端定时配置自动同步防 409；静默刷新抽屉保留脏表单保护与选区；首屏先鉴权再拉子页防并发 401，并为停用会话卡片补齐视觉标识。
- **双端 Liquid Glass 光学与交互深化**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`static/liquid-glass.js`）：
  - 升级日夜三段四级玻璃材质透光阶梯、立体四边高光棱线、主次按钮穹顶光泽与弹窗内嵌控件质感；为活跃折射透镜新增按压微膨胀弹性反馈（静止零消耗），扩展桌面高光追光覆盖范围。
- **回归测试与公开截图同步**（`tests/test_audit_fixes.py`、`tests/browser_*.py`、`docs/assets/`）：
  - 新增 `test_v1142_backend_audit_regressions` 及双端浏览器防回归断言，全部 **509 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张视觉审阅后的匿名公开截图与 SHA-256 清单。

## 1.14.1 — 2026-12-26

- **后端控制面与发言生命周期缺陷修复**（`gui.py`、`core/messager.py`）：
  - `gui.py` 新增 `_invalidate_state_cache()` 并在 `_release()` 任务结束时主动失效 `_STATE_CACHE`，避免 Windows 同文件系统时间戳同体积覆写 `state.json` 后 `/api/status` 返回陈旧缓存。
  - 修复 `api_status()` 构造 `candidate_replies` 候选回复时误传 `{}` 给 `judge_replies()` 导致群专属成功/失败判定词漏检的问题（提前构造并传入 `safe_group`）。
  - 修复 `/api/messager/start` 的 `preset_id` 分支缺失 `show_browser` 布尔类型校验的问题，非法非布尔值统一返回 400。
  - 修复 `core/messager.py` 的 `_is_finished_slot_sticky()` 未排除 `stopped_by_cutoff=True` 槽位的问题，与 `_slot_can_continue()` 判定保持完全一致。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路缺陷修复**（`static/workbench.js`、`static/app.js`、`static/mobile.js`、`static/mobile.css`、`static/liquid-glass.js`）：
  - **签到工作台与规则编辑**：`taskRow()` 行内「补查反馈」按钮放宽至 `row.confirm !== 'success' && row.can_recheck`，补齐 `failed && !error && can_recheck` 场景；在 `pointerdown` 捕获点击目标 `lastPointerDownEl`，规则编辑器与群聊发言页修改目标会话 ID 失焦直接点取消、选群、只读检查或刷新话题时不再抢跑后台 `/api/topics` 扫描；`choose-batch` 判重统一剥 `#` 并防空项、`busyAllowedActions` 补全 `refresh-chooser`、点击锁 `scopedPart` 补全 `data-key`。
  - **群聊发言与手机遥控弹窗**：`messagerStartModalHtml()` 修正 `batch_size === 1` 不再误显示「批间休息」；预约弹窗支持显式 `useDraft` 参数，取消勾选「预约前同步保存表单修改」时预览条数与 ETA 立即回退为已保存方案，且草稿保存成功而预约接口失败时自动移除已失效勾选框并刷新主页面；手机遥控弹窗基于 `lan_ips`/回环/当前来源构造 `nativeUrlSet` 精准标记自定义公网地址（`data-custom="1"`），清空并保存时彻底移除旧自定义公网项不再回弹。
  - **弹窗边界、日志与未登录门禁**：窄屏日期/时区选择器 `openPickerDom()` 右对齐后二次复查左边界防越出视口；`loadLogs()` 主动筛选/重置且关闭自动跟随时归顶，轮询刷新保留滚动位；勾选 `windows_enabled` 兜底初始化补全 `min_count`/`schedule_mode`/`daily_enabled`/`once_enabled`；首屏子页拉取增加令牌弹窗门禁防未登录带 hash 误弹 401 Toast。
  - **移动端 `/m` 与触屏反馈**：系统页无 SendKey 但服务端已开启通知时，取消勾选 `#m-noti-enabled`/`#m-noti-issues` 后不再被 `disabled` 锁死；`mobileMessagerSummarySig()` 补全 `phase`、`next_send_at`、`next_auto_retry_at`、`stop_reason`、`risk_error`、`logs.length` 与末条日志摘要，确保运行阶段与日志变化即时同步刷新；`MOBILE_UI_ONLY_ACTIONS` 补全 `run-todo`/`run-account` 及非抽屉 `run-chat`、点击锁补全 `data-key`；Bottom Sheet 脏表单保护扩展至 `#m-reserve-form` 与 `#messager-auth-import-form`，清空输入同步复位 `sheetFormDirty`；修复 `.m-banner` 缺失 `position: relative; overflow: hidden;` 导致高光伪元素溢出；修复触屏连点高光前未 `clearTimeout(touchGlowTimer)` 的闪灭问题。
- **Liquid Glass 光学引擎与空间分层深化**（`static/liquid-glass.js`、`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`gui.html`、`mobile.html`、`static/theme.js`）：
  - 升级基于 Snell 折射曲线的凸面 Squircle 边缘置换图（中心绝对零畸变、边缘平滑羽化），为 `#lg-refract-rim` 引入微色散 RGB 边缘折射，并在弹簧透镜滑行期间注入速度驱动 `--lg-travel` 动态光晕（静止零消耗）。
  - 增强明暗双主题四级玻璃透光阶梯与 `.ambient-backdrop::after` 棱镜光带；为 `.pipeline-strip`、`.history-filters-panel`、`.messager-corpus-file-card`、`.save-bar.is-dirty`、`.job-banner`、`.m-topbar`、`.m-seg` 补齐动态 1px 菲涅尔棱线与镜面追光及 `prefers-reduced-motion` 降级；修复 `dialog[open]:not(.m-sheet):hover` 避免干扰移动端抽屉；升级双端玻璃卡片、图标环与按钮弹簧微馈，并将 `<meta name="theme-color">` 融色至日间 `#d6e6fa` / 夜间 `#080d1a`。
- **回归测试与公开截图同步**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_messager.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `test_v1141_backend_audit_regressions`（4 项后端回归）及桌面端、群聊发言、移动端 9 项端到端回归断言；全部 **508 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张视觉审阅后的匿名公开截图与 SHA-256 清单。

## 1.14.0 — 2026-12-26

- **后端核心、调度与运维缺陷修复**（`web_engine.py`、`core/proxy.py`、`core/updater.py`、`core/messager_auth.py`、`core/messager_corpus.py`、`core/messager_schedule.py`、`core/messager.py`、`gui.py`）：
  - **引擎、代理与更新器修复**：将 `WebEngine` 的 `_redirect_to_k_if_drifted()` 提升为实例方法 `ensure_web_k()` 以修复扫码会话 drift 纠偏死代码；`_send_image()` 置 `_media_dispatch_attempted = True` 时同步置 `_dispatch_attempted = True`；修复 Windows 下 `file://C:/...` 本地 PAC 路径误拼为 `//C:...`；`core/updater.py` 在 `deferred_swap` 分支保留既有退避计数，并移出 `finally` 复位 `swapping` 避免未传回调时卡死 `in_progress=True`。
  - **发言授权与语料性能**：`_persist_revocation_state_locked()` 先验签磁盘旧吊销表后再采信 `prev_seq`，防止损坏或伪造高 `seq` 永久锁死同步；新增轻量缓存函数 `stat_corpus_txt_file()`，避免 `scheduler_tick` 每 5 秒阻塞全量读取大语料 TXT。
  - **发言调度、并发与生命周期修复**：修复重启前 `paused`/`stopping` 槽位在重启后自动复活续发（新增 `auto_resume_blocked`）；`iter_scheduled_windows()` 支持 `auto_disabled=True`，修复 `join_checkin` 子时段无法取消预约；修复 `scheduler_tick` Pass 1/2 竞态重复认领与 `start()` 配额余量校验；`_rebuild_resumable_segments()` 跳过 `w_start >= hard_stop_ts` 的次日滚动窗并按已发数扣减 `min_count`；`save_tasks()` 放行冲突手动子时段避免锁死方案保存；`rename_corpus_file()` 同步更新待启动队列并刷主槽位；`dismiss_runs()` 拒绝关闭含 `pending_deletes` 的槽位；修复 `enqueue_checkin_tasks()` 同 `id` 多记录误消成功计数；统一 `pause()`、`resume()`、`adjust_paused()` 对 `CLEANUP_SLOT`、`sending_finished` 与过点 `stop_time` 的边界处理（不静默顺延 24 小时）；`_run_delete_pass()` 单独处理 `LoginRequiredError` 与锁竞争延迟重试；`/api/messager/start` 非 `preset_id` 分支补齐并透传 `ignore_windows`。
- **桌面端 `/` 与移动端 `/m` 全页面交互链路修复**（`static/core.js`、`static/messager.js`、`static/workbench.js`、`static/views.js`、`static/automation.js`、`static/app.js`、`static/mobile.js`）：
  - **关键漏导入修复**：修复 `static/app.js` 顶部漏导入 `views.js` 导出的 `inspector`，根治签到工作台点击表格行切换右侧详情面板时抛出 `ReferenceError: inspector is not defined` 的问题；全量扫描 `static/*.js` 确认无其他漏导入。
  - **桌面端交互修复**：`api()` 报错透传 `err.status`；拆分 `testingProxyDraft` 与 `testingProxyCloud` 独立测通状态；`messager.js` 对齐 `batch_size==1`/`rest_every` 预估、`not_logged_in` / `logged_in === false` UID 提示与 `normalizeHhmmInput` 校验；顶栏横幅遍历全部运行槽位防副账号风控熔断被掩盖；`renderMessagerRuntimeCard()` 与 `loadLogs()` 保护输入框焦点光标、日志展开态与滚动位置；`saveAutomation()` 精确合并 `low_resource_mode`；`syncMessagerDraftScheduleOnly()` 支持按 `windowId` 局刷；修正手机遥控弹窗 `public_url` 优先级与清空自动回填；语料重命名 `maxlength` 对齐后端 `60`；修复顶栏「立即启动发送」对新建空白草稿与已保存预设的 `preset_id` 判定；`recheck-from-plan` 优先读 `chats_by_account`；`edit-selected` 归一化 `#` 与 `@username` 大小写；`activeActionLocks` 细粒度按 `account`/`id`/`jti`/`adjustSlot` 加锁；保留 v1.12.1 跨筛选保留隐藏勾选、仅统计和作用于可见行的契约。
  - **移动端交互修复**：补齐 `cancelling` 更新态、`draft_warning` 异常汇总、失效 `accountFilter` 自动复位、`system` 页日志自动滚底、槽位焦点与日志滚动保留、完整摘要签名、`switchTab`/`hashchange` 立即同步透镜、快捷补查按钮、`apply-update` 同步重启分支、细粒度操作锁、`sheetFormDirty` 防误关草稿保护以及 `m-automation-form` 409 自动重载配置提示。
- **Liquid Glass 视觉升级**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`static/liquid-glass.js`）：
  - 深化日间、夜间及跟随系统三段玻璃材质 Token（更通透的层叠渐变、极光氛围色温与双层镜面高光）；新增纯 CSS Apple Liquid Glass 原生胶囊滑动开关（保留原生 checkbox 语义与 `prefers-reduced-motion` 降级）；升级 `.theme-switch`、`.task-surface > .filters`、`.lg-lens`、`.brand-mark`/`.m-brand-mark` 穹顶玻璃反光及微凹磨砂搜索框；微调凸透镜折射边缘厚度（`pill: 21`、`rim: 20`）与 RGB 微色散；移除重复的 `dialog[open]` 动画覆盖规则。
- **防回归测试与公开截图更新**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_messager.py`、`tests/browser_mobile.py`、`docs/assets/`）：
  - 新增 `test_v1140_backend_audit_regressions`（10 项后端回归）及桌面端、群聊发言、移动端端到端回归断言（含 `browser_ui.py` 行点击更新 `.inspector h2` 校验与 `browser_messager.py` 单/多账号测试桩一致性修复）；全部 **507 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新 3 张视觉审阅后的匿名公开截图与 SHA-256 清单。

## 1.13.0 — 2026-12-25

- **关键 BUG 与稳定性缺陷修复**（`gui.py`、`web_engine.py`、`core/runner.py`、`core/messager_auth.py`、`core/messager.py`）：
  - **接口 500 修复**：修复 `gui.py` 中 `api_messager_resume` 与 `api_messager_adjust` 调用 `_messager_slot_account_for_run_id` 漏传 `cfg` 参数导致按 `run_id` 恢复或微调任务时抛出 `TypeError` 返回 500 的问题。
  - **浏览器引擎健壮性与泄漏防护**：为 `WebEngine._disarm_in_capture()` 增加 `0.5s` 超时并在 `open_chat()` 切群前与 `close()` 关闭前断开文档级 `MutationObserver`（同群监听/补查返回时保留捕获器避免漏捕闪现消息），并在 `_IN_COLLECT_JS` 的 `aliases` 淘汰时同步清理 `aliasKeys`；将 `_navigate('@username')` 由固定 `1.5s` 睡眠升级为 `4.5s` 动态轮询（含 `rejected_pids` 防误点重试）；`_dismiss_media_preview()` 增加 `page.is_closed()` 防卫避免已关页产生误导性草稿告警；`HeadlessQrLoginSession.run()` 增加 `/a/` 漂移检测与最多 3 次 `ensure_web_k()` 自动纠偏。
  - **跨进程锁与冗余落盘修复**：在 `core/runner.py` 提取 `_launch_with_lock_retry()` 为 `_probe_account` 补齐与签到一致的账号锁短暂退避重试；为 `core/messager_auth.py` 的 `import_tokens()` / `remove_token()` 补齐跨进程 `messager-auth.lock` 文件锁并在进锁后刷新缓存签名；移除 `core/messager.py` `scheduler_tick` 仅排入内存 `_pending_queues` 时的 2 处冗余 `_save_state()`。
- **渐进式模块化拆分（不推倒重写）**（`core/messager_corpus.py`、`core/messager_schedule.py`、`core/messager.py`）：
  - 从 `core/messager.py`（9,093 行 → 7,999 行）拆出独立子模块 `core/messager_corpus.py`（本地私有语料库与多 `.txt` 语料文件管理，含 LRU 读缓存与写后失效）与 `core/messager_schedule.py`（时间窗、预约、最晚停止、30 分钟签到保护窗、ETA 估算、`MessageDeck` 与 `compute_next_delay` 纯算法），主模块保持完整门面导出与 monkeypatch 兼容。
- **后端读缓存与双端渲染/轮询性能优化**（`core/messager.py`、`core/scheduler.py`、`core/notifications.py`、`core/updater.py`、`gui.py`、`static/app.js`、`static/mobile.js`、`static/liquid-glass.js`）：
  - 为 `load_tasks()`（含 `copy_result=False` 快速只读路径）、`scheduler.read_runtime()`、`notifications.last_status()`、`updater.read_update_status()` 新增基于 `(path, mtime_ns, size)` 的读缓存并在写入后失效；`gui.py` 的 `read_cfg(readonly=True)` / `_fast_load_state(readonly=True)` 用于只读状态接口，`/api/messager` 新增 `?include_local_corpus=0` 轻量开关。
  - 桌面端 `static/app.js` 新增 `syncNavigationDom()`、`selectOverviewRow()` / `syncOverviewSelectionDom()`，导航切换与行详情/勾选操作改为原地局部更新不再重建 `.lg-lens` 与整张任务表，并保留同页 `.table-scroll` 滚动位置；移动端 `static/mobile.js` 通过 `mobileMessagerSummarySig()` 按摘要变化按需拉取 `/api/messager?include_local_corpus=0`；`static/liquid-glass.js` 的 `syncLiquidGlassLenses()` 改为三阶段读写分离，并缓存 `activeGlowRect`（250ms TTL + `scroll`/`resize` 失效）与 O(1) 按压元素引用追踪。
- **防回归测试与验证**（`tests/test_audit_fixes.py`、`tests/browser_ui.py`、`tests/browser_mobile.py`）：
  - 新增 `AuditV1130FixesAndPerfTests`（9 项单测），补充桌面端导航透镜/表格局部更新与移动端 `include_local_corpus=0` 断言；全部 **506 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误。

## 1.12.4 — 2026-12-24

- **后端核心、引擎、API 与运维脚本深度审计修复**（`core/messager.py`、`web_engine.py`、`gui.py`、`app.py`、`core/`、`checkin.py`、`deploy/install-cloud.sh`、`tools/privacy_check.py`）：
  - **发言核心与草稿引擎**：修复 `MessagerService()` 未传 `base_dir` 时 `_save_state()` 必抛 `TypeError`；为 `start()` / `continue_unfinished()` / `cleanup_pending_deletes()` 增加启动失败回滚与锁释放保护；引入跨进程墓碑（`_deleted_pd_sigs` / `_dismissed_run_ids`）防止合并保存复活已删记录并补齐 `daily_runs`、`daily_counts`、`last_sent_*` 账本合并；`_send_batch()` 在首条前复查停止、暂停与签到忙态；`_sleep_cancellable()` 支持 `absolute_wall_ts` 防止暂停恢复平移等待；`WebEngine._restore_draft()` 无 `img[alt]` 时沿用真实 `inner_text()` 换行，含 `img[alt]` 时还原 Emoji 文本防止纯/图文 Emoji 草稿重复粘贴与误报；修复论坛文件夹进入 `ready(3)` 校验、`HeadlessQrLoginSession` 锁超时与 2FA 残留错误过滤及 Enter 兜底判定。
  - **控制台并发安全与数据一致性**：`api_remote_access()` 改用独立 `config.lock` 不再抢占 `round.lock`；`api_config_save()` 拦截同批「删旧号 + 改名撞名」冲突，删除账号后清理暂存 UID 文件并刷新旧/新账号 UID 缓存；损坏 YAML 下 `/api/status` 返回 `200` 与 `cfg_error` 降级并在保存合法配置后清零 `BOT['cfg_error']`；`_schedule_graceful_restart()` 因忙跳过时复位 `updater._PROGRESS['in_progress']` 防锁死；`bot_loop()` 透传 `chats_by_account` 精准过滤通知（含显式选中停用项）；`runner._web_account_worker` 扩大 `try...finally` 确保 `reply_second_pass` 中途取消仍刷盘已发项到 CSV；`updater.start_async_update` 预取消置 `cancelled` 且 `AutoUpdateScheduler.tick()` 忽略 `ok=False`；`migration.import_cloud_bundle()` 空 `local_storage` 不破坏既有 Profile；`app._collect_cli_locks()` 覆盖真实 `<safe_name>.lock` 且迁移探活即放不自死锁；`config.py` 拒绝 `[localhost]` / `[example.com]`；`checkin._merge_unresolved_retry_map` 跳过停用项；`deploy/install-cloud.sh` 强化凭据临时文件清理并保持纯 LF；`tools/privacy_check.py` 增采本地 `.uid.json` 与授权台账敏感标识。
- **桌面端 `/` 与移动端 `/m` 全链路交互缺陷修复**（`static/app.js`、`static/views.js`、`static/messager.js`、`static/mobile.js`）：
  - **桌面端 `/`**：`loadLogs({fromPoll})` 区分轮询与用户显式筛选/重置（保留空日志轮询不冲刷 `#log-search`）；`drawEditor()` 改为仅以 `state.editor.lastError` 为单一真源，彻底根治规则编辑动作变动、图片上传或话题刷新后旧错误复活；`#schedule-time` 失焦补零同步 6 步闭环预览；`saveConfig()` 在 `automationDirty` 下同步改名/过滤已删账号及未单独改动的 `low_resource_mode`；`clear-session` 按钮常驻 DOM 随登录态实时切换 `hidden`/`disabled`；预约与授权弹窗报错自动滚入视口；1s 定时器改用 `extractMessagerRuns`；`inFlightActions` 扩充并拆出 `busyAllowedActions` 防止按钮解锁错误；`save-remote-public-url` 同步更新 `#remote-url-select`；`normalizeHhmmInput()` 升级支持单位分钟（如 `8:5` → `08:05`）。
  - **移动端 `/m`**：`renderBanner()` 将 `state.authBlockedMsg` 提至最顶部防止 403 被 `!s` 早退或旧运行槽位掩盖，并在同步成功及令牌验证后自动清空；系统页顶栏刷新传 `{force:true}` 强制重载日志；扫码完成补发成功提示；快捷编辑/预约弹窗编辑清错、报错滚入视口、时间失焦补零并补齐 `stop_time` 早于预约启动窗结束时间校验；点击锁区分 `MOBILE_BUSY_ALLOWED_ACTIONS`。
- **Liquid Glass 光学与动效深化**（`static/liquid-glass.js`、`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`docs/assets/`）：
  - `buildDisplacementDataUrl` 升级为物理凸透镜球面折射剖面（中心锐利零畸变 + 边缘 `sin(acos(1 - u))` 菲涅尔弧度羽化），微调 `#lg-refract-pill` 微色散为 `4.2 / 5.2 / 6.3`、`#lg-refract-rim` 为 `3.2`，扩展高光追踪覆盖 `.pipeline-strip`、`.history-filters-panel`、`.log-output`。
  - 同步升级日间、夜间及跟随系统三段 Token（景深光场、棱线、高光冠、凹面输入框内影与流动光泽进度条）；移除 `dialog[open]:hover` 硬切闪烁；移除可滚动 `.inspector` 绝对定位 `::before`/`::after` 改多层高光边框消除滚动断层（保留与 `.row-run button` 同为 `var(--panel)`）；`.metric-card` 新增 `::before` 平滑镜面高光与语义微光；扩展 `url(#lg-refract-rim)` 至 `.toast` 与 `.save-bar.is-dirty`；升级移动端顶栏、悬浮药丸 `.m-tabbar`、`dialog.m-sheet` 与抓手光泽、`.m-kpi` 语义底缘微光及 `.m-seg` 凹槽。
- **防回归测试与公开截图更新**（`tests/test_audit_fixes.py`、`tests/browser_*.py`、`docs/assets/`）：
  - 新增 `AuditV1124FixesUnitTests`（16 项后端防回归测试）及桌面端、定时页、移动端交互回归断言；全部 **497 项单元测试 + 52 项自检 + 7 套 GUI 浏览器验证** 100% 通过且零 JS 错误；更新视觉审阅后的 3 张匿名公开截图与 SHA-256 清单。

## 1.12.3 — 2026-12-24

- **桌面端 `/` 全链路交互缺陷修复**（`static/app.js`、`static/views.js`）：
  - 修复 `restart-service` 锁释放分支误拼为 `restart-update`，避免重启重连窗口期间按钮被错误解锁重复提交；修复 `recheck-selected-chats` 在 `startJob()` 成功前提前清空勾选导致失败丢选。
  - 修复规则编辑器 `drawEditor()` 重建弹窗时丢失滚动位置及异步补绘吞掉 `#editor-error` 校验错误的问题；新增 `topicsRemotePending` 标记，关闭正在执行远端 `/api/topics` 扫描的规则编辑器时自动发送 `/api/cancel` 释放账号锁（关闭普通弹窗或判定词沙盒绝不误发取消），并在编辑字段、切话题或点击刷新/选群时及时清理旧错误。
  - 修复 `logsView` 空状态下后台轮询冲刷 `#log-search` 输入内容（拆出 `logsBodyHtml()` 与 `#logs-body` 局部更新）；修复 `saveAutomation()` 合并共享字段后未调用 `syncConfigDirty()` 导致未保存指示器误常亮；修复 `new-messager-draft` 未调用 `resetMessagerTransientContext()` 造成旧探针报错污染新草稿；修复 `save-remote-public-url` 未剥离 URL 中的 `#token=` / `?query`；修复删除账号与导入云端迁移包后遗留筛选与勾选态；修复 `#messager-max-concurrency` 输入越界值静默夹紧后 DOM 未回写。
- **移动端 `/m` 与后端边界修复**（`static/mobile.js`、`core/messager.py`）：
  - 修复 `renderMessagerRuntimeOnly()` 在保护态未先修剪过期草稿、未校验 `status === 'paused' && !cleanup_mode` 与单槽位 DOM 结构导致的调参表单卡死，以及多槽位增减时未同步增删节点问题；总览账号卡与单账号确认弹窗对齐 `isRunnableTodo`，避免对已全成或同系统阻断账号开放空跑；系统页新增 `syncMobileAutomationDirty()` 与「放弃修改」按钮（改回原值自动复位干净态并解锁测试推送）；扫码弹窗关闭/取消后主动调用 `refreshAll(true)` 消除横幅滞留；`.m-seg` 状态筛选切换改为局部刷新 `#m-checkin-list` 保留搜索框焦点并触发透镜滑行动画。
  - 修复 `core/messager.py` `adjust_paused()` 对未来窗口段计算容量时将窗口开始前等待时长计入可发时长的问题（改以 `max(window_start, now_dt)` 起算）；补充 `AuditV1123FixesUnitTests` 与桌面/自动化/话题/移动端浏览器端到端回归断言。
- **Liquid Glass 光学引擎与双端材质深化**（`static/liquid-glass.js`、`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`docs/assets/`）：
  - 根治容器整块重建（如桌面筛选条与移动端分段器）时滑动透镜因 `!hadEl && !sameContainer` 强制闪切的动效缺陷，新增近邻容器几何坐标记忆以延续欠阻尼弹簧滑行（Travel），并接入轻量 `ResizeObserver` 防容器尺寸变化导致透镜错位；同步微调胶囊与浮层 SVG 微色散置换曲线。
  - 同步升级日间、夜间与跟随系统三段 Token，深化 `L0 → L1 → L2 → L3` 四级景深与极光氛围光场对比；将悬停镜面光斑重构为独立 `--glass-specular-overlay` + `opacity` 合成层淡入淡出（避免 `background-image` 硬切与文字泛白），增强主按钮弧形高光冠、凹面输入框内阴影与滑行透镜光晕，更新视觉审阅后的 3 张匿名公开截图与 SHA-256 清单。

## 1.12.2 — 2026-12-20

- **桌面端 `/` 与移动端 `/m` 全链路交互 BUG 修复**（`static/app.js`、`static/mobile.js`、`static/core.js`、`static/views.js`、`static/workbench.js`、`static/messager.js`、`static/automation.js`）：
  - **桌面端 `/`**：修复规则编辑器输入框失焦触发话题读取时同步重建 `#modal` 销毁按钮、以及 `endPointer` 在 `pointerup` 时同步触发 `flushDeferredUiUpdates()` 整页重绘导致吞掉按钮点击的竞态缺陷；修复复制规则模板复用弹窗与 `close` 守卫、单账号签到载荷、切号重置勾选与筛选、暂停调参焦点保护与多槽位差异增删、扫码轮询死锁、`showModal` 弹窗状态隔离、后台体检不强覆弹窗、上传并发锁与上下文校验、测代理局部刷新（补齐 `proxyCheckResultHtml` 导入、`#cloud-proxy-check-result` 容器与按钮图标文案保留）、未改动已保存预设直接按 `preset_id` 启动、以及日志自动跟随与过滤防冲刷等问题。
  - **移动端 `/m`**：补齐配置异常/任务失败/发言风控横幅与令牌失效重开弹窗入口；修复 SendKey 失效允许取消勾选保存、升级重连期间禁用重启并改为原地更新保留告警、403 提示不被静默吞掉、日志/授权/Tab 请求序号防竞态、Bottom Sheet 遮罩按 `pointerdown`+`click` 矩形外关闭、只读体检确认与结果弹窗、409 自动重载及授权错误滚入视口；同步修复 `hydrateAuthImages` 去重、旧版论坛缺 `topic_id` 双 `selected`、`recheck-all` 排除停用目标与发言预检 `stop_time` 校验。
- **后端并发安全、核心业务与基础设施加固**（`gui.py`、`app.py`、`checkin.py`、`web_engine.py`、`core/`、`deploy/install-cloud.sh`、`tools/`）：
  - **并发、锁与状态准确性**：引入 `_ACCOUNT_BUSY_LOCK` 快照彻底消除 `gui._lock ↔ MESSAGER._lock` AB-BA 死锁；`core/locks.py` 支持可选超时等待并补 `__del__` 兜底；`_release_trigger_round_lock()` 覆盖释放/取消/关闭路径消除 `round.lock` 泄漏；修复 `core/state.py` `record_last()` 中 `if mark_date is not None:` 抢先匹配 `False` 的布尔子类缺陷，确保确凿未发时正确回滚当日标记；`core/messager.py` 跨进程加锁合并状态、逐条持久化进度、复核停止/暂停、跨午夜锚点与不连坐联动。
  - **安全校验与基础设施**：加固 `gui_token` 可见 ASCII 校验、非回环 Host 拦截、仅回环来源信任转发头、`web_proxy` 校验与全链路代理凭据脱敏；修复损坏 `config.yaml` 覆盖写、吊销列表跨进程文件锁防回退、纯文本草稿无损恢复与 `assert_destination` 空话题核对、迁移包重复条目与扩展名白名单、更新器路径穿越校验与 Win 延迟替换超时中止、发布构建严格清单校验及 `install-cloud.sh` 凭据隐匿与原子写；补充 `V1122AuditFixTests` 回归测试并更新浏览器测试夹具。
- **双端 Liquid Glass 视觉深化与公开截图更新**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`static/liquid-glass.js`、`docs/assets/`）：
  - 同步升级日间、夜间与跟随系统三段玻璃材质阶梯、多层极光环境光场、微色散置换折射曲率与羽化、动态高光棱线、按钮弹簧微馈、微凹磨砂输入框与液态进度条；补充移动端弹窗滚动穿透锁定与运行日志换行保护，并更新视觉审阅后的 3 张匿名公开截图与 SHA-256 清单。

## 1.12.1 — 2026-12-18

- **全栈交互链路 BUG 排查与闭环修复**（`gui.py`、`static/app.js`、`static/workbench.js`、`static/views.js`、`static/messager.js`、`static/mobile.js`）：
  - **后端接口与全量补查**：修复 `_queue('recheck')` 遍历未判断停用账号（`account.enabled === False`）与停用群（`group.enabled === False`），以及当今日状态 `_last` 缺少某账号或群键时因默认空字典误判触发 `KeyError` 500 崩溃的缺陷；重构 `_messager_slot_account_for_run_id()` 与 `_scan_conflict_message()`，修复 `/api/messager/continue` 仅传 `run_id` 时被其他无关账号扫描状态误拦的问题；为 `/api/messager/probe` 与 `/api/messager/auth/detect_uid` 分配独立任务类型标识（`messager_probe` / `detect_uid`），并补充 `/api/messager/auth/sync` 请求体严格校验。
  - **桌面端 `/` 全链路交互**：工作台勾选批量操作及执行预览严格按当前可见筛选结果过滤并随切换账号筛选器自动收敛，`recheck-from-plan` 与批量补查统一放宽至全部非成功且 `can_recheck` 会话；修复规则编辑器在话题加载中修改会话 ID 卡死在加载态、判定词沙盒弹窗关闭误向后台发送 `/api/cancel`、批量复制全部跳过仍清选/未重绘、`clear-system` 留空字符串与未清空输入框、账号改名卡片标题不实时更新、`messagerRunsSig` 序列化结构与空跑长度解析不一致、暂停/停止微调草稿残留及多账号续发误传 `show_browser`；修复脏表单启动/预约预览所见即所得与实际提交脱节、手改目标会话未清话题列表、批间休息说明文案滞后、时间点选未联动 6 步闭环预览、`accounts` 数组乱序误判脏以及自动化保存未同步更新 `effectiveLowResourceMode`。
  - **手机端 `/m` 交互与局部刷新**：将 `computeStatusSig` 拆分为结构签名与运行时签名，结合增量 DOM 同步在单/多账号发言轮询期间局部更新进度条、相位、倒计时与 ETA 而不再整页重绘导致已展开日志折叠或滚动条复位；修复 `overviewView()` 联动发言按钮过滤未生效预约与已完成预设、停用账号禁用与待办数精确提示；系统页输入实时刷新未保存徽章与测试推送禁用态并在失焦补零时间；快捷编辑联动停止时间禁用框并严格校验全整数参数；扫码弹窗失败态补齐重取二维码、2FA 提交成功后补发提示，所有确认抽屉统一改为请求成功后再关闭以防失败丢失操作上下文。
- **双端 Liquid Glass 视觉深化与统一体验优化**（`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`static/liquid-glass.js`）：
  - 同步升级日间、夜间及跟随系统三段玻璃材质参数（微调毛玻璃模糊度与色彩饱和度、升级 `--lens-bg` / `--lens-shadow` 焦散阴影与四级景深对比），为 `.lg-lens` 补充 1px 动态菲涅尔边缘棱线高光并提升各玻璃表面的镜面追踪范围与丝滑淡出动画（`--lg-active: 0`）。
  - 为桌面模态弹窗新增弹性玻璃入场与顶缘棱光、统一按钮弹簧微馈与桌面/手机双端悬浮卡片棱线响应；移除桌面 `< 650px` 窄屏底栏冗余顶蓝条，改由滑动玻璃透镜统一承担视觉焦点，并同步更新视觉审阅后的公开匿名截图与哈希清单。

## 1.12.0 — 2026-12-18

- **桌面端与手机端 Liquid Glass 光学视觉深化与布局修复**（`static/design-tokens.css`、`static/liquid-glass.js`、`static/app.css`、`static/mobile.css`）：
  - 统一日间、夜间与跟随系统三段 Token，明确 `L0 → L1 → L2 → L3` 四级空间景深与表面透光阶梯，补充 `.ambient-backdrop::before` 环境景深光场、`.lg-lens::after` 顶部反光、卡片弯月高光带（`--glass-sheen`）及进度条玻璃光泽。
  - 将静态 `SVG` 置换图升级为 `220×64` 胶囊透镜与 `256×96` 浮层曲面两套高分辨率几何映射，引入微色散通道折射（`#lg-refract-pill` 与浮层边缘滤镜 `#lg-refract-rim`）、基于指针速度的微形变物理阻尼、动态倾角 1px 流动棱线高光（`--lg-angle`）及触屏点按短暂反馈，并同步完善 `prefers-reduced-motion` 与无 `backdrop-filter` 兜底降级。
  - 修复桌面工作台在 `< 650px` 窄屏模式下 `.sidebar` 继承 `backdrop-filter` 劫持底部固定导航包含块导致的顶栏重叠错位问题，并增强夜间模式下吸顶 `.topbar` 的边界高光与文字可读性。
- **全栈后台接口、并发锁、网络代理与工具部署缺陷修复**（`gui.py`、`app.py`、`web_engine.py`、`core/`、`deploy/install-cloud.sh`、`tools/`）：
  - **本地控制面与安全加固**：`core/config.py` 严格校验 `gui_host` 为合法 IP 或 RFC 主机名；`gui.py` 为 `_require_token()` 新增跨站 `Origin` 与 `Sec-Fetch-Site: cross-site` CSRF 拦截及回环模式 `Host` 白名单，修复 `api_config_save` 批量改名二阶段异常遗漏回滚与目录误删、`api_messager_probe`/`api_messager_auth_detect_uid` 预取消竞态锁死、`api_remote_access` 越权覆盖 `CHECKIN_GUI_TOKEN` 环境变量及遗漏监听恢复开关、`_trigger_service_restart` 加锁复核空闲、写入接口缺少重启/更新互斥保护、以及 `_external_request_mobile_url` 与 `api_remote_public_ip` 直连探测边界。
  - **网络代理、迁移导入、更新器与运行内核**：`core/proxy.py` 修复 `file://localhost/` PAC 路径解析及无协议头 `SOCKS5_PROXY`/`SOCKS_PROXY` 识别，并对异常文本、`detected_proxy` 与 `check_network_readiness()` 输出脱敏凭据；`core/notifications.py` 为显式及系统 HTTP 代理网关故障补充回退直连与连接清理；`core/migration.py` 校验迁移包会话名/草稿名防路径穿越并将覆盖目录纳入 `.pre-import.bak` 原子回滚与 `finally` 清理；`core/updater.py` 补充 Windows 替换文件锁重试、Unix `swap-plan.json` `0o600` 权限、异步启动保留预取消信号及全大小写代理环境变量传递。
  - **签到、发言与部署脚本**：`core/runner.py` 兼容 `45s`/`60s` 动态首次打开超时重试；`web_engine.py` 在 2FA 提交密码全部返回路径确保复位 `password_submitting`；`core/paths.py` 修复独立包登录参数传递、`core/diagnostics.py` 支持环境变量覆盖及 IPv6 归一化、`core/messager_auth.py` 将随包 `revocation.json` 纳入签名基线、`core/messager.py` 对齐语料重命名同步、可续发断点槽位删除拦阻与清理保留判定；`app.py`、`deploy/install-cloud.sh`、`tools/privacy_check.py`、`tools/fetch_builds.py` 与 `tools/verify_deployment.py` 分别修复浏览器安装断点、迁移文件锁检查、升级探活读取配置端口与 Python < 3.12 语法兼容性、先校验后原子落盘等缺陷。
- **双端前端交互与低版本浏览器兼容修复**（`static/app.js`、`static/mobile.js`、`static/core.js`、`static/corpus.js`、`static/workbench.js`、`static/messager.js`、`static/views.js`）：
  - `static/corpus.js` 移除正则后行断言以兼容 iOS 15–16.3 Safari；`static/core.js` 修复时间戳判空、Fetch 统一附加 `X-Requested-With` 及鉴权图片 `Blob URL` 释放与 401 处理；`static/messager.js` 对齐前后端滑窗上限估算算法。
  - 桌面 `static/app.js` 与手机 `static/mobile.js` 修复 2FA 密码提交后的轮询纪元竞态与超长接口超时设置、按发言槽位精准隔离局部微调刷新避免丢失用户输入、为手机端总览/列表/重签新增防误触二次确认弹窗并补全详情页错误原文/草稿告警/候选回复，以及修复手机端定时与系统配置草稿防覆盖、升级权限控键和跨轮询输入/选区保护。

## 1.11.2 — 2026-12-16

- **手机遥控公网地址探测、持久保存与任务运行中平滑生效**（`gui.py`、`core/config.py`、`core/migration.py`、`static/app.js`）：
  - 新增 `gui_public_url` 配置项（支持云端导入导出自动保留当前主机默认公网访问地址），并新增 `GET /api/remote-info/public-ip` 直连绕过代理探测服务器公网 IP；桌面「手机遥控」弹窗新增**「探测公网 IP」**与**「保存为默认地址」**，并自动标识仅检测到 VPC 内网 IP 的云主机场景、优先将 `gui_public_url` 置于建议列表首位，同步补充云服务器与 Clash 系统代理排障指引。
  - 修复 `POST /api/remote-access` 在签到/扫描/发言任务运行期间保存配置被直接拒绝的问题：允许落盘保存 `gui_host`、`gui_token` 与 `gui_public_url` 并返回 `deferred_restart: true` 提示，待任务空闲或手动重启后生效；修复 `core/config.py` 校验 `gui_public_url` 缺少 `urllib.parse` 导入的问题。
- **双端「授权管理」弹窗与未登录账号状态展示修复**（`core/messager_auth.py`、`static/messager.js`、`static/design-tokens.css`、`static/app.js`、`static/mobile.js`）：
  - 修复授权弹窗账号列表将已启用账号误显示为「未启用」的回归缺陷，正确展示「已授权 · 永久有效」等真实状态与汇总计数。
  - 基于 `.loggedin` 与离线 LevelDB 认证证据精准区分「尚未登录（`not_logged_in`）」与「待识别真实 UID（`uid_unknown`）」：对未登录账号在授权条按已登录账号分母统计、隐藏无效的「识别 UID」按钮并在桌面/移动端预设卡统一采用中性 `tag-auth-pending` 徽章；修复弹窗列表嵌套内滚动裁切、标题与账号行纵向间距过紧问题，并在 1 秒轮询及点击打开抽屉静默刷新期间保留输入框草稿、焦点与滚动位置。
- **Windows 代理网络抖动自愈、高延迟论坛打开超时优化与更新防毒文件锁重试**（`core/proxy.py`、`web_engine.py`、`core/messager.py`、`core/updater.py`）：
  - 将 `verify_telegram_connectivity()` 默认重试次数提升至 `2` 次（`0.8s / 2.0s` 退避），减少代理/TLS 瞬时 `UNEXPECTED_EOF_WHILE_READING` 误判中断；`web_engine.py` 将 `open_chat()` 总导航超时由 45 秒放宽至至少 60 秒并延长话题直跳及重载前等待判定；`core/messager.py` 清理待删队列捕获网络预检异常时改为 `deferred_retry` 顺延 15 秒重试而不消耗常规重试次数；`core/updater.py` 在 Windows 下为解压写入与 SHA-256 校验增加防毒软件瞬时 `PermissionError` 退避重试。

## 1.11.1 — 2026-12-16

- **离线 LevelDB UID 自动识别与授权校验完善**（`core/messager_auth.py`、`tools/messager_license.py`、`gui.py`、`static/app.js`、`static/mobile.js`）：
  - 新增零依赖纯 Python 只读 Chromium LevelDB LocalStorage 解析器（支持 `.log` WAL、Snappy 压缩 `.ldb`/`.sst`、UTF-8/UTF-16LE 键值与按 `seq` 合并墓碑，并配合 O(1) 文件签名防重复读盘）：导入授权码、查询状态、执行预检或版本更新重启后若缺失 `.uid.json`，自动从已登录账号本地 Chromium profile 提取真实 Telegram 数字 UID 并落盘缓存，直接同步为「已授权」状态；`POST /api/messager/auth/detect_uid` 不再优先读取过期 `.session.applied.bak`。
  - 修复 `tools/messager_license.py` 默认 `nbf` 导致的跨机时钟偏差未生效拦截，`verify_entry` 对 `nbf == iat` 自动容忍 `CLOCK_SKEW_TOLERANCE`（300 秒）并对显式未来生效时间保持严格拒绝；吊销列表导出校验 `--seq > prev_seq` 防版本号回退，吊销同步修复时钟回拨停摆与损坏缓存带旧 `ETag` 触发 304 锁死；修复桌面端 `renderMessagerAuthBarOnly()` 漏刷新 `#messager-account` 下拉框授权标签。
- **修复手机遥控端无法访问（`net::ERR_CONNECTION_REFUSED`）及局域网/反代适配**（`gui.py`、`static/app.js`、`static/views.js`、`static/mobile.js`、`static/mobile.css`、`static/design-tokens.css`、`mobile.html`）：
  - 新增 `POST /api/remote-access` 与桌面「手机遥控」弹窗内嵌**一键开启局域网监听**表单（自动切换 `0.0.0.0`、可选自定义或自动生成记住访问令牌 `gui_token` 并平滑重启，全局设置新增快捷入口；当 `CHECKIN_GUI_HOST` 被环境变量锁定时给出 `/etc/telegram-checkin.env` 指引），并在非回环态提供安卓端 `ERR_CONNECTION_REFUSED` 排障清单；`GET /api/remote-info` 支持反向代理 `X-Forwarded-Proto`/`X-Forwarded-Host` 首选外部地址；`_discover_lan_ips()` 过滤 `198.18.0.0/15` TUN 虚拟网卡网段，优先排序非 `.1` RFC 1918 私网地址。
  - 修复 `::` 监听优先双栈绑定（`0.0.0.0:port [::]:port`）、`_close_waitress_server()` 兼容 `MultiSocketServer` 及 `_probe_existing_gui()` 探活；修复 `/m` 移动端 `100vh` / `88vh` 兼容回退、`mobile-web-app-capable` 元标签、日志详情展开与滚动位置跨 1 秒刷新保持、单群/全量补查按 `can_recheck` 控制、快捷编辑取消自动撤回保存拦截、退出锁定清空 `#token-input`、`visibilitychange`/轮询/Tab 并发竞态，以及 `static/core.js` 对低版本 WebView 的 `copy`、`getSavedToken`、`notify` Popover 兼容保护。
- **后端、更新器、迁移回滚与云部署脚本加固**（`web_engine.py`、`gui.py`、`core/messager.py`、`core/notifications.py`、`core/updater.py`、`core/migration.py`、`deploy/`）：
  - `web_engine.py` 将 `.uid.json` 路径严格绑定至 `self.profile.parent`，防止自定义/测试 profile 污染正式 `data/web_profiles/`；`gui.py` 修复 `_assert_not_updating()` 同时检测更新文件锁与进程状态、`/api/config/parse` 支持校验含非回环 `gui_token` 的 YAML、`/api/config` 同批大小写重命名碰撞保护与首次失败清理、`_scan()` 调度前异常锁死。
  - `core/messager.py` 与 `core/notifications.py` 修复滑窗限速异常未来时间戳钳位、`start()`/`continue_unfinished()` 抢锁失败保留排队队列、批内授权失效停机通知（`auth_expired_stop` 在 `only_on_issues=True` 时仍告警推送）；`core/updater.py` 修复外部更新锁竞态下本进程进度永久卡 5%；`core/migration.py` 失败回滚恢复既有账号伴生文件；`deploy/install-cloud.sh` 修复空参校验、保留既有 `gui_token`、探活增加 `--noproxy '*'` 并在失败时回滚拉起旧服务、新增 `firewalld` 提示与 systemd `StateDirectoryMode=0700`。

## 1.11.0 — 2026-12-15

- **新增自动发言账号混合授权系统与高性能防错体系**（`core/ed25519.py`、`core/messager_auth.py`、`tools/messager_license.py`、`web_engine.py`、`core/messager.py`、`core/migration.py`、`gui.py`、`app.py`、`static/`）：
  - **零依赖 RFC 8032 Ed25519 混合授权**：新增纯标准库 Ed25519 验签与签发工具（紧凑 `TCML1` 授权码严格绑定真实 Telegram 数字 UID、有效期与唯一 `jti`），离线验签为主确保断网零阻塞，并支持每 6 小时后台低频同步带签名防回放 `seq` 与隐私加盐 UID 哈希的吊销清单（`auth/revocation.json`）及轻度单调时钟防回拨校准。
  - **多源 UID 提取与双门禁防绕过**：`WebEngine.resolve_self_user_id()` 优先从 `localStorage` 亚毫秒只读提取活跃账号真实 UID（多槽位冲突自动回退 DOM 活跃头像交叉仲裁），并在登录、扫码 2FA、迁移导出导入与预检时自动缓存 `.uid.json`。所有发言入口（启动、预约、断点续发、暂停恢复、联动队列、调度轮询及发前最后闸门）实施启动前门禁 A（免拉起未授权浏览器）与发前实登门禁 B（0 条发送前实时防换号顶替与篡改，慢网读不出 UID 安全 Fail-Closed 退避）；运行中途授权到期平稳停发并继续放行已发出消息的自动撤回清理队列。
  - **零阻塞性能与签到解耦容错**：采用文件 `(mtime_ns, size)` 签名内存索引缓存（O(1) 毫秒级查表，轮询零加密运算），`.bak` 自动回退与非法 JSON 安全降级，**彻底隔离授权检查与每日自动签到、只读补查、草稿恢复及通知推送**（授权异常绝不阻塞签到）；账号改名、清会话与删号同步原子维护 `.uid.json`，云端迁移包包含发言数据时自动携带 `messager-license.json`（永不导出私钥）。
  - **双端交互与接口**：新增 `/api/messager/auth` 系列接口及 `--status` `messager_auth` 概览；桌面端 `/` 与手机端 `/m` 均新增 Liquid Glass 授权状态条与管理弹窗（一键识别/复制 UID、批量导入与移除 `TCML1` 授权码、手动同步吊销状态）。
- **开源协议变更为 CC BY-NC 4.0，并清理历史旧版上传附件**（`LICENSE`、`README.md`、`README_EN.md`、`tools/prune_old_releases.py`）：
  - 全文切换为 **Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)** 开源协议（署名-非商业性使用），同步更新双语文档与徽章；新增 `tools/prune_old_releases.py` 清理早期历史版本上传的发行压缩包并完整保留全部更新说明。
- **全量代码审查与多端稳定性修复**（`core/`、`web_engine.py`、`gui.py`、`app.py`、`checkin.py`、`static/`、`telegram-checkin.spec`、`tools/`）：
  - **随包授权基线与前端布局/二维码修复**：`telegram-checkin.spec` 与 `core/diagnostics.py`、`tools/smoke_portable.py` 纳入随包基线吊销清单 `auth/revocation.json` 与 `/m` 移动端全资源检查；修复 `static/mobile.css` 中 `@media (max-width: 380px)` 花括号错位导致所有宽度退化单列及 `mobile.js` 联动按钮重复 `class` 属性失效问题；修正 `static/qrcode.js` Version 11-M 纠错码字长度（`20 -> 30`）使 214–251 字节遥控链接生成合法可扫二维码。
  - **授权校验与群聊发言引擎加固**：`core/messager_auth.py` 同步按 UID 哈希吊销授权码状态、`check_account_prelaunch()`/`get_status_summary()` 保留系统时钟回拨提示、增加 2 MiB 下载限流与 `bool` 元数据防御、新增 `invalidate_all_caches()`；`core/ed25519.py` 严格校验 Base64URL 字符与填充；`core/messager.py` 与 `web_engine.py` 修复 `max_per_minute` 批前超窗未跳出外层、`resume()`/`adjust_paused()` 容量漏算每分钟上限、开启限速传入 `0` 静默放行、9 处跨 DST 耗时偏差、发后已获正式 ID 仍被残留 `.is-error` 误回滚、中途关闭自删遗留待删队、中途授权停发补写错误日志并禁止继续拉起排队、`remove_account()` 运行锁保护与顶层 `task` 清理、`summary()` 损坏 `reservation` 容错、`delete_corpus_file()` 拦阻待自动重试断点槽位，以及 2FA 隐藏 `.error` 节点阻断错误提示。
  - **数据清理与双端实时交互同步**：修复 `core/migration.py` 遗留裸 `dcId` 伪登录判定、`gui.py` 删号失败异常标志时序与移除账号残留 `.uid.json` 污染、云端导入刷新授权缓存、语料上传流式限长、`app.py --update` 检查 `scheduler.lock`/`messager-scheduler.lock`/`messager-run-*.lock` 与 `checkin.py` 补查传递 `today`；桌面端 `/` 与手机端 `/m` 修复授权弹窗操作及运行时轮询同步预设卡片授权徽章、`mobile.js` 改读真实 `progress`/`activity` 横幅进度、多账号暂停微调防串槽、更新失败复位与预约起止同点校验、`app.js` 停止时间失焦归一化与初始 hash 参数解析。

## 1.10.0 — 2026-12-15

- **群聊发言新增「每分钟（60 秒）内发言数量上限（`max_per_minute`）」配额及持久化滑窗保护**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`、`static/mobile.js`、`static/design-tokens.css`、`static/app.css`）：
  - 在方案配置与暂停微调新增每分钟上限开关及上限设置（关闭为不限，开启为 `1–60` 条/60 秒，提供常用快捷预设），实时计入预计完成耗时与风控/时间段可达性预检，并在启动确认弹窗及预设卡片直观标注。
  - 在运行状态持久化每目标群的 `recent_send_timestamps` 滑窗账本，发送批前等待循环、批内冷却与发前最后一道原子闸门同步核验 60 秒滚动计数；无论经历暂停恢复、停止重开还是重启进程从磁盘接续，均严格遵守每分钟发言数量死线；`adjust_paused()` 拦截已发完等待删除的误操作、按分段余量重算总条数并校验 `max_per_minute`。
- **全面强化 `/m` 手机端远程控制全链路稳定性**（`mobile.html`、`static/mobile.js`、`static/mobile.css`、`static/core.js`、`static/qrcode.js`）：
  - `consumeHashToken()` 与 `saveToken()` 安全解码并持久保存访问令牌（畸形 `#token=` 不抛出异常或白屏）；升级 `api()` 超时控制、非 JSON 错误兜底、轮询互斥与网络断连指数退避重连，支持服务升级/重启检测后自动恢复与清晰状态提示。
  - 拆分签到列表局部渲染容器使搜索过滤期间保持焦点与输入法不收键盘；消除对象形态 `feedback_hint` 引起的 `[object Object]` 展示并用中文标签显示会话类型；2FA 提交与状态轮询互斥并增量刷新，避免打断输入密码；快捷编辑与暂停微调补全 `max_per_minute`、`corpus_file` 切换与 `dirty` 防覆盖保护；全局互斥锁防止手机触屏连点并发重入；内置 QR 编码器扩展至 Version 15-M 并补充 XML 属性转义以承载完整含令牌访问链接。
- **继续深化双端 Apple Liquid Glass 设计系统与交互体验修复**（`static/liquid-glass.js`、`static/design-tokens.css`、`static/app.css`、`static/mobile.css`、`mobile.html`）：
  - 按 Apple Liquid Glass 光学层次补全明暗主题 `--glass` 与 `--brand-shadow` 令牌及无 `backdrop-filter` 回退策略；修复 `pointerleave` 捕获误清高亮、优化切页透镜首帧防闪烁与先布局后显影、调整羽化与 SVG 滤镜避免边缘伪影，并为移动端卡片、底栏、分段控件补齐动态高光与按压缩放质感，消除 `mobile.html` 深色模式首绘闪烁（FOUC）。
  - 修复桌面端 `.picker-popover` 右界挤扁越界与向上翻折穿入 `.topbar` 的问题；修复桌面/手机升级进度条回退及空阶段滞留、`syncLinkedMessagerDom` 丢失按钮焦点、日志非自动跟随时跳顶、选择器重绘丢滚焦、`tz-search` 输入卡顿、语料长按 Unicode 码点拆分保护多行段子完整性，以及远程链接 `http(s)` 协议校验与防剪贴板 Toast 泄露令牌。
- **修复多处后端潜伏缺陷**（`core/messager.py`、`core/proxy.py`、`core/runner.py`、`web_engine.py`、`gui.py`）：
  - 修复 `core/messager.py` `_browser_slot(..., ignore_hard_stop=True)` 异常退出生成器协议违反、多时段分段续发边界与跨零点放行、单次预约仅在最终入队成功后消费、`scheduler_tick` 账号占用/保护期退避及重命名/删号清理限速时间戳账本。
  - 统一 `core/runner.py` `_group_selected_for_web_round()` 确保 `recheck=True` 只筛当日未确认且可补查群聊；收紧 `web_engine.py` `is_logged_in(allow_relogin=False)` 对裸 `dcId` 的误判；升级 `core/proxy.py` 正则完整脱敏含 `@` 特殊字符的代理凭据日志；增强 `gui.py` 全局 500 JSON 异常处理、静态资源 `Cache-Control: no-store`、扫描写盘 `round.lock` 加锁、探针异常释放浏览器槽、配置重命名并发传参及仅输出真实监听端口建议。

## 1.9.0 — 2026-12-15

- **新增 Apple Liquid Glass 手机端远程控制界面 `/m` 与桌面顶栏扫码联动**（`mobile.html`、`static/mobile.css`、`static/mobile.js`、`static/design-tokens.css`、`static/theme.js`、`static/liquid-glass.js`、`static/qrcode.js`、`gui.py`、`gui.html`、`static/app.js`）：
  - 抽离 `static/design-tokens.css` 与 `static/theme.js` 为桌面端 `/` 与手机端 `/m` 的唯一视觉与主题真源，并扩展 `static/liquid-glass.js` 支持双端共享弹簧滑动透镜与动态高光；内置零外链纯前端 QR 编码器 `static/qrcode.js`，桌面顶栏新增「手机遥控」二维码弹窗，支持多网卡局域网 IP 探测（`GET /api/remote-info`）、自定义地址、`#token=` 本地免输导入（自动抹除地址栏哈希）与回环监听提醒。
  - 新增 `/m`（含 `/mobile` 重定向及 PWA `/manifest.webmanifest`）四标签页控制台：**总览**（2×2 KPI、快捷调度、账号扫码 + 2FA）、**签到**（多维筛选与会话详情/单群补查 Bottom Sheet）、**发言**（运行态实时卡片与暂停微调、预约与方案快捷编辑）、**系统**（定时与通知、网络/代理体检、检查更新与运行日志），全面通过 `390px` / `320px` 零横向溢出验证。
- **修复群聊发言任务意外中断后不自动重试的问题**（`core/messager.py`、`checkin.py`、`gui.py`、`static/messager.js`）：
  - 发前网络／代理异常 `ProxyConnectivityError` 纳入批内 `MAX_TRANSIENT_RETRIES = 12` 瞬时重连退避；`send_text()` 正常返回后立即退出派发危区并保护发后状态检测抖动，确保已发出消息必入账不漏记不重发；`LoginRequiredError` 仍保持 0 次重试不死循环。
  - 放宽断点续发至 `0 <= sent < total` 的可恢复 `failed` / `interrupted` 槽位（覆盖第 1 条前意外失败场景），新增 `MessagerService.scheduler_tick()` 第三阶段退避自动续发（`MAX_AUTO_RESUME_RETRIES = 6`，前端状态卡实时倒计时横幅提示）及统一开机自愈 `resume_boot_interrupted()`。
- **将发言任务「最晚停止时间（`stop_time`）」从预约时间迁入方案配置顶层**（`core/messager.py`、`static/messager.js`、`static/app.js`）：
  - `stop_time` 升级为方案顶层独立开关与字段，双向兼容并自动迁移旧版 `reservation.stop_time`；无论手动立即启动、预约启动、签到联动启动、子时段启动、开机续发或暂停运行中微调，均强制校验并记录持久化 `hard_stop_ts`，到达截止点即平稳停发并照常完成待删消息撤回；预约弹窗改为只读展示方案停止时间。

## 1.8.0 — 2026-12-13

- **暂停中的群聊发言支持任务卡内联实时调整**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`）：
  - 新增 `POST /api/messager/adjust` 与 `MessagerService.adjust_paused()`：仅当目标账号处于已暂停且非发信过渡／清理状态时，可直接在「发言执行状态」任务卡内动态调整剩余发送条数（步进按钮 `-5 / -1 / +1 / +5` 与直接输入，同步换算总条数并校验剩余时间段上限）、每批连续条数、句间与批休间隔、发后自动撤回开关及秒数、是否显示发送窗口，并支持在已有语料库时热切换不同语料 `.txt` 文件；提供「应用调整」与原子生效的「保存并继续」。
  - 运行循环（`_run_loop`、`_sleep_cancellable`、`_send_batch`）在恢复后动态同步最新 `deck_ref`、每批数量、节奏区间、分段配额与可见选项；轮询刷新跳过已聚焦微调控件的卡片，防止用户输入中途被冲刷。
- **全面升级 Apple Liquid Glass 液态玻璃设计系统**（`static/liquid-glass.js`、`static/app.css`、`gui.html`、`static/app.js`）：
  - 新建轻量零依赖光学动效引擎 `static/liquid-glass.js`：离屏 Canvas 生成圆角 SDF 折射置换贴图仅贴附于 `.lg-lens` 滑动玻璃透镜（特性检测及减少动效偏好自动回退，正文与控件保持 100% 锐利），并以全局单代理与二阶阻尼弹簧驱动侧边导航、主题开关与筛选栏透镜平滑滑移，同时支持卡片动态高光与按压微馈。
  - 全面重构 `static/app.css` 为 Daylight（日间）与 Midnight（夜间）双主题液态玻璃视觉体系，加入环境光斑背板、多层磨砂透光、边缘高光棱线、Apple System Blue 语义色及自适应 `<meta name="theme-color">`，严格满足 WCAG AA 对比度与桌面至 `320px` 全断点零溢出布局，并同步更新匿名夹具预览截图。
- **修复发言任务槽多显示与旧任务幽灵残留**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`）：
  - 优化 `_summarize_slot_locked`、`is_finished_slot_sticky()` 与 `_prune_finished_runs_locked()`，精确按账号隔离统计 `pending_delete_count`，屏蔽非活跃 `__cleanup__` 幽灵槽，并在新一轮启动时自动清理早期非粘性已完结旧槽位（保留同轮并行同伴与待处理失败／续发／待撤回任务）；前端以 `summary.runs` 为权威列表按账号严格去重，防止跨轮回跳。
  - 新增 `POST /api/messager/dismiss` 与 `MessagerService.dismiss_runs()`，支持一键「关闭」单个已结束任务卡或「清除已结束」批量收拢。
- **支持批量导入、管理与切换多份大型 `.txt` 语料，突破 5,000 条导入限制**（`core/messager.py`、`gui.py`、`static/corpus.js`、`static/messager.js`、`static/app.js`、`core/migration.py`、`tools/privacy_check.py`）：
  - 手动文本语料池与 `generateMessagerCorpus()` / `splitCoherentText()` 默认上限提升至 **`50,000` 条**；新增本地流式语料 `.txt` 库（存放于 `data/corpus_txt/`），单文件最高支持 **`100,000` 行 / 16 MB**（每行最长 500 字符，自动识别 UTF-8 BOM / UTF-8 / GB18030 等编码，超出 500 字长行安全跳过并统计）。
  - 新增 `GET /api/messager/corpus_files`、`/upload`、`/rename`、`/delete` 与 `/preview` 接口，前端支持批量上传、下拉一键秒切不同语料库、前 5 行即时预览、改名联动 presets/runtime 同步、删除保护（被常用预设或运行任务引用时阻止误删）与一键切回手动编辑；云端迁移包在勾选包含发言数据时自动随包校验同步 `data/corpus_txt/`，隐私历史检查同步覆盖该目录。

## 1.7.1 — 2026-12-13

- **彻底修复云端 Windows 代理预检报 `SSL: CERTIFICATE_VERIFY_FAILED` 错杀正常节点**（`core/proxy.py`、`core/notifications.py`、`core/diagnostics.py`、`web_engine.py`、`requirements.txt`、`requirements.lock.txt`、`telegram-checkin.spec`、`tools/smoke_portable.py`）：
  - 引入 `certifi` CA 证书捆绑并随五平台独立运行包与打包烟雾检查分发（确保内含 `cacert.pem`）；`build_ssl_context()` 融合系统证书库与 `certifi` 证书链，统一覆盖 Telegram 预检、Server酱通知（含直连/异常清理）与更新探测通道，消除精简版 Windows Server 缺失 GoDaddy G2 等根证书引发的校验失败。
  - `_probe_candidate_with_protocol_retry()` 对 `socks4://` 可达端口明确放行由浏览器校验，对仅本机 Python 证书校验失败的节点自动执行只读二段复核（仅当严格网络可通且仅因 Python 根证书差异失败时放行并生成 `tls_warning` 交由 Chromium 内置根证书独立校验，不错误回退 SOCKS5）；非法显式代理不再触发 30 端口无效扫描。
  - 新增全局设置 **`skip_proxy_preflight`**（工作台「账号与规则 → 全局设置」可一键勾选），允许用户显式跳过任务前网络预检直接交由浏览器连接。
- **全面检修核心引擎、多账号并发、后端、更新器与日志工具链**（`web_engine.py`、`core/runner.py`、`core/logic.py`、`checkin.py`、`core/messager.py`、`core/migration.py`、`core/config.py`、`gui.py`、`core/updater.py`、`core/locks.py`、`app.py`、`core/log.py`、`tools/privacy_check.py`、`tools/maintenance.py`）：
  - **异步取消、登录态与防重发加固**：浏览器 `close()` / `send_image()` / `HeadlessQrLoginSession.run()` `finally` 全链路启用 `asyncio.shield` 防止二次取消中断清理与泄漏；`is_logged_in()` 超时后二次核验 `_page_auth_state()` 阻止空壳 DOM 误判并保住 `.loggedin` 标记；`send_text()` 按钮点击后严禁再按 `Enter` 重发，并结合 `_composer_residue_info()` 将 Telegram `<img alt>` 表情转回字符防止草稿残留误判；`delete_own_message()` 对跳转历史切片未达到目标范围的场景拒绝误判 `already_gone`。
  - **并发、跨午夜与 DST 精度**：新增 `resolve_max_concurrency()` 按宿主机物理内存自动收敛并发上限（≤2.6 GB → 1、≤4 GB → 2、其余 → 3）；`button_only` 点击异常仍补全 `button_mid` 与只读补查资格，当场捕获成功反馈自动置完结；`checkin.py` 与 `bot_loop()` 透传 `today` 防跨午夜漂移并统一纳入可取消任务作用域；`core/messager.py` 以 `_elapsed_sec()` 修复跨夏令时计时偏移、加入 `mtime` 配置缓存并在停机时同步清锁。
  - **后端安全、热更新、日志与隐私**：收紧非本机监听 Fail-Closed 令牌兜底、`.bak` 状态回退、`auto_update` 白名单、非列表 `groups` 校验、IPv6 监听格式化、失效 `swap_plan_path` 重启拦截及 `--update` CLI 运行态互斥检查；更新器 403/429 降级清空 `etag` 并合并保留并发已安装字段，无 `PySocks` 时安全规避传给 `pip` 的 `socks*` 代理并脱敏日志；修复 64 位 Windows `ctypes` 句柄声明与日志轮转占锁冷却保护，扩充隐私扫描及维护清理锁异常防护。
- **修复前端逻辑与 Graphite 样式对比度回归**（`static/core.js`、`static/views.js`、`static/automation.js`、`static/app.js`、`static/app.css`）：
  - 拆分草稿与云端测通状态及请求序号并分级提示 `tls_warning` / 通道失败；保留 `auto_update.proxy`；修复初始化时序、纯文字空消息漏检、未完成批量勾选停用会话、删号残留账号筛选、扫码弹窗失效状态/2FA 更新/轮询退避、批量加群先全检再写入、定时预览实时同步、日志筛查保焦点与 `Escape` 清词顺序；修复 4 处 CSS 级联倒置、 warning 横幅边框、链接按钮样式、触屏选择器触发器高度、`<meta name="theme-color">` 同步及 `--faint`/主按钮徽标 WCAG AA 对比度。

## 1.7.0 — 2026-12-12

- **重新设计并重构 Web 工作台界面与主题**（`static/app.css`、`gui.html`、`static/app.js`）：
  - 全面重写样式表为「Graphite 石墨」设计系统：中性灰白画布 + 靛蓝强调色，统一设计令牌（画布 / 内容页 / 卡片三层表面、文本层级、发丝边框、语义色、阴影、圆角与控件高度），日间与夜间（含跟随系统）共用同一套令牌，语义色在配对表面上保持 WCAG AA 对比度。
  - 重做应用外壳：桌面端内容区改为悬浮于画布上的圆角内容页，侧边导航采用紧凑行高与白底选中态，运行状态改为侧栏底部状态卡；主题切换改为纯图标分段控件，并在切换瞬间暂停过渡动画，消除控件半程混色；新增浏览器 `theme-color`。
  - 统一重做按钮、输入框、自定义下拉箭头、状态徽标、标签、表格、检查器、弹窗、提示条与时间 / 时区选择器等组件；运行中会话增加呼吸指示点，弹窗与提示条增加轻量入场动效（遵循减少动态效果偏好）。
  - 保留全部功能、交互、无障碍名称与测试锚点，响应式断点（1024 / 736 / 390 / 320）与移动端底部导航保持无横向溢出；公开截图已按匿名夹具重新生成并更新审核清单。

## 1.6.10 — 2026-12-12

- **彻底修复云端 Windows 开启 VPN/代理仍提示未开启的预检误报**（`core/proxy.py`、`core/migration.py`、`gui.py`、`static/core.js`、`static/app.js`）：
  - **多维度 Windows 代理发现与容错解析**：新增 `_parse_windows_proxy_server()` 容忍尾分号、多协议与空白（`https=` 正确映射为 HTTP CONNECT、`socks=` 映射为 `socks5://`），新增 `_read_local_pac_proxies()`（严格限制本机回环或本地 `file://` PAC）、`_parse_winhttp_settings_blob()` 与 `_read_windows_registry_proxies()`，覆盖 `HKCU`、开机自启 `SYSTEM` 服务场景下的已加载桌面用户 `HKEY_USERS` 配置单元、`WinHttpSettings` 及 `ProxyEnable=0` 下正在监听的历史回环代理低优候选；扩展 `COMMON_PROXY_PORTS` 至常见 VPN/代理默认端口并使用高并发亚秒级探测，同步放宽可达性 TCP 超时并兼容 `localhost` 双栈回环、清洗代理 URL 尾斜杠。
  - **双栈直连防黑洞、回环协议纠偏与旧 `direct` 兼容回退**：直连连接器新增 `_connect_dual_stack()` 分段分配 IPv4/IPv6 超时以防 TUN 模式下的 IPv6 黑洞吞掉整轮超时；本机回环 `http://` 探测遇协议不匹配时自动对同主机端口补试 `socks5://`；兼容旧版 `--adapt-cloud` 遗留的 `web_proxy: direct` 配置——裸直连不通但检测到活跃本地代理打通时自动兜底放行（`fallback_from_direct=True`）并在控制台展示温馨提示；显式指定具体 `web_proxy` 时严守多账号出口隔离红线绝不静默绕过，仅在端口未监听时附带系统活跃代理只读诊断提示；修改网页版代理输入框即时清除前端旧自检结果。
- **彻底修复登录态未失效却提示需要扫码登录（含切换版本/重启场景）**（`web_engine.py`、`core/migration.py`）：
  - **修复 `_AUTH_STATE_JS` 透明度/不可见/离屏幽灵登录框误判**：`visBox()` 显式传入 `{checkOpacity: true, checkVisibilityCSS: true}` 并结合祖先链 `display/visibility/opacity` 与视口交集校验，当视口内已存在真实可见的主聊天区或搜索栏时优先判定已登录，彻底屏蔽残留渐变或滑出视口的 `#auth-pages` 遮罩误判。
  - **跨版本凭证统一识别、自动切回 Web K 与重载复核保标记**：抽离 `has_telegram_auth_storage()` 与 `_HAS_TELEGRAM_AUTH_JS`，全面兼容 Telegram Web K 多账号与新版键（`user_auth`、`account1..4`、`dc1..5_auth_key`、`auth_key_fingerprint`）；`is_logged_in()` 自动纠正落入 `/a/` 或 `/z/` 的路径并写回 `kz_version='K'` 切回 Web K，等待总超时放宽至 35 秒，有本地凭证但停在登录骨架达 10 秒时自动执行一次 `reload()` 复核，且复核后只要本地凭证仍存在就**绝不删除 `.loggedin` 标记**（改抛会话同步超时错误而非扫码失效）；`resolve_chromium_launch_options()` 在完整 Chromium 与 `headless_shell` 共存且无版本降级时优先统一使用完整内核，避免有头扫码与无头运行双内核交替读写同一 Profile 破坏登录态。
- **修复全面检修发现的潜伏缺陷**（`core/messager.py`、`core/diagnostics.py`、`core/updater.py`）：
  - 新增 `LoginRequiredError` 并在 `MessagerService._send_batch()` 中直接拦截终止，避免真正未登录时陷入 8 次瞬时重连死循环，同时保留本地凭证仍在但同步超时时的自动重连自愈能力。
  - 统一 `core/diagnostics.diagnose(network=True)` 复用 `verify_telegram_connectivity()`，使 `--doctor --network` 与控制台一键测通、任务前预检口径完全一致。
  - 修复 `core/updater.spawn_deferred_swap_helper()` 在更新包暂存后若进程曾重启再点击重启启用时未刷新 `swap-plan.json` 内 `parent_pid` 的竞态缺陷，确保等待当前正在退出的进程释放锁后再覆盖替换。

## 1.6.9 — 2026-12-11

- **修复上版本更新后的登录态误判与无法签到/发信回归**（`web_engine.py`）：
  - **消除已登录过渡态误判扫码**：从 `SEL_AUTH` 移除 Telegram Web K 已登录加载过渡期仍短暂携带的 `body.has-auth-pages` 与裸 `#auth-pages`，引入 `_AUTH_STATE_JS` 结合 `localStorage.user_auth` 持续校验，仅在真实可见的扫码／手机登录表单出现时判定未登录，防止误删 `.loggedin` 登录标记。
  - **消除空聊天框折叠回复条阻断发送**：`preserve_draft()` 校验 `.reply-wrapper` 物理尺寸（`height >= 12 && width >= 20`）并剥离 `.reply-cancel`、图标按钮与 PUA 字符（如 `\ue956`），根除 Web K 空聊天框常驻零高度折叠 `.reply-wrapper` 误判为 `blocked_state='reply'` 导致打开浏览器后无法签到和发送消息的问题；同步加固 `send_text()` 首次点击返回 `not_found` 时的短等待。
- **新增任务前 VPN/代理连通性预检与控制台一键测通**（`core/proxy.py`、`web_engine.py`、`core/runner.py`、`core/messager.py`、`core/notifications.py`、`gui.py`、`core/migration.py`、`static/*`）：
  - 新增 `verify_telegram_connectivity()`、`check_network_readiness()` 与 `ProxyConnectivityError`：在签到、体检、会话扫描、扫码登录及群聊发言（发送、预检、自动清理）启动浏览器前先探测代理端口与 Telegram Web 连通性，未打通即零发送安全拦截并提示明确原因（同步接入 Server酱异常归纳）；验证通过后复用到浏览器启动，避免二次探测竞态。
  - 控制台新增 `POST /api/network/check` 接口，「账号与规则 -> 全局设置」（支持未保存草稿直测）与「定时与通知 -> 云端运维」新增一键测通按钮，实时展示 Telegram 与 GitHub 通道及延迟；`adapt_config_for_host()` 将未监听的全局及账号级本地回环代理改为清除以恢复自动探测，更新代理候选在 `web_proxy='direct'` 时仍附带活跃本地代理选项。
- **彻底修复云端自动检查更新与 Windows 覆盖安装替换**（`core/updater.py`、`gui.py`、`app.py`、`start_*.bat`、`static/automation.js`）：
  - 补导 `_fetch_latest_via_web_redirect()` 缺失的 `build_opener_for_proxy` 并支持 `HEAD` 失败自动回退 `GET`；`check_for_updates()` 支持手动 `force_refresh=True`、严检缓存 `mode/target/sha256_url` 防止 HTTP 304 死循环并清零失败退避；`read_update_status()` 在失效暂存计划清理后自愈 `update_available`；`start_async_update` 与 `apply_update(_from_async=...)` 消除前端竞态同时避免同步调用锁死 `AutoUpdateScheduler`；取消连续失败 3 次永久放弃上限，改为封顶 24 小时退避后自动重试。
  - 强化 Windows 退出后无锁替换与平滑重启：`gui.py` `_close_waitress_server()` 触发 `server.trigger.pull_trigger()`，`run()` 退出前调用 `server.task_dispatcher.shutdown()` 与 `logging.shutdown()` 彻底释放端口与句柄；`spawn_deferred_swap_helper()` 优先绝对路径 `powershell.exe`；`_build_windows_swap_ps1()` 延长等待退出至 45 秒、安全清理同安装目录前缀残留应用/Playwright 进程（兼容无权限系统进程）、替换循环内同步启用同卷 `.upgrade_trash` 移走兜底、写状态前校验 `VERSION` 与目标版本一致、按 `show_console` 用 `Start-Process` 保留可见控制台并检测接替进程秒退，同时修正 `start_gui.bat`/`start_checkin.bat` 退出码 `0` 不卡在 `pause`；前端升级卡片在 `last_swap_result === 'failed'` 时显示回滚提示与重装按钮。
- **检修其他隐性 BUG**（`gui.py`、`core/migration.py`）：
  - 修复服务启动时在 `BOT['loop'].run_forever()` 运行前同步调用 `MESSAGER.continue_unfinished()` 必报 `[断点自动恢复] 后台事件循环尚未就绪` 的缺陷，改为通过 `BOT['loop'].call_soon()` 在事件循环就绪后立即接续；从 `_HEADLESS_RENDER_ARGS` 移除诱发无头 Chromium `Target crashed` 的 `--disable-software-rasterizer`。

## 1.6.8 — 2026-12-10

- **新增群聊发言任务预约「每日最晚停止时间（`stop_time`）」与顶层状态同步**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/workbench.js`、`static/app.js`）：
  - 在整套方案预约弹窗新增**「设定每天最晚停止时间」**勾选开关与 `HH:MM` 输入框（支持 `H:MM` 失焦自动补零，支持晚于启动窗结束时间的同日截止或早于启动时间的跨零点次日凌晨截止，自动拒绝与开始时间相同或早于启动时间窗结束点的无效设置）；取消预约保留原 `stop_time` 便于复用，显式置空即可清除。
  - 运行达到每日最晚停止时间后安全停发剩余消息并记录 `stopped_by_cutoff`，**绝不强行加速或压缩设定的句间／批间间隔**；已发送且开启「自动撤回」的消息继续执行到期自动清理，当日完结后不触发 `auto_resume_messager` 自动续发，次日起按预约计划恢复；过点启动亦自动跳过。
  - 完善 `_sync_primary_state_locked()`、`default_runtime_state()` 与 `_default_slot_state()` 对 `hard_stop_time`、`hard_stop_at` 与 `stopped_by_cutoff` 的同步，使预约排队栏、预设卡片、顶部运行栏与工作台关联任务卡片一致显示截止时间提示。
- **全面升级工具设置、账号配置、群聊规则管理与前端交互体验**（`core/config.py`、`gui.py`、`static/*.js`、`static/app.css`）：
  - 新增**账号级 `enabled` 启停开关、列表排序与账号级独立代理 `web_proxy`**（支持在账号面板独立配置与清空规范化），以及**群级 `enabled` 启停开关、单群独立 `reply_wait_seconds`（0–3600 秒）等待上限、跨账号复制规则**。
  - 动作规则升级支持**多图列表上传与安全隔离预览**：新增 `/api/images/upload`（严格限制在 `BASE_DIR/images` 目录内）与带 `X-Content-Type-Options: nosniff` 响应头的 `/api/images/preview`，前端通过 `X-Token` 拉取 Blob 鉴权展示缩略图。
  - 完善前端稳定性与交互细节：规则弹窗支持 `Ctrl+S` 快捷提交、设置页通过 `_effective_low_resource_mode` 准确回显轻量省资源模式实际生效状态、新增 `web_proxy_host` 配置支持、基于配置快照的精确未保存脏检查、未保存发言草稿防丢守护与定时冲突实时提示同步。
- **检修签到全链路、云端安全校验、事务一致性与分发包校验**（`core/config.py`、`core/runner.py`、`core/messager.py`、`web_engine.py`、`gui.py`、`tests/test_distribution.py`）：
  - **收紧非本地监听鉴权与调度边界校验**：修正 `_is_loopback_host('0.0.0.0')` 原先误判为回环的漏洞，严格限制仅 `127.0.0.1` / `localhost` / `::1` 免令牌，非本地 `gui_host` 强制要求设置 `gui_token` 或 `CHECKIN_GUI_TOKEN` 环境变量；启用每日定时任务强制校验至少存在一个已启用账号及已启用群；多步动作与群组校验报错补充明确上下文。
  - **全链路运行与浏览器引擎细节修复**：`run_web_round()` 与 `_web_account_worker()` 跳过已停用账号／全停用群账号及单群 `enabled: false` 目标，保留显式指定单账号／单群执行通道；校准 `web_engine.py` 对发送不确定点击与回复预览／删帖前的边界防护；`api_cloud_import()` 对非回环服务保留既有 `gui_token` 并调用 `MESSAGER.reload_from_disk()` 同步重启前状态。
  - **状态与事务一致性加固**：`api_config_save()` 自动剥离元数据键、对 `schedule.accounts` 去重并校验关闭空定时，删号同步清理 `state` 并提示残余本地会话，配合 `MESSAGER.apply_account_changes()` 与 `restore_account_snapshot()` 保证账号改名／删除原子回滚；`_scan()` 清理 `topic_chat` 首尾空白，`api_delete_account()` 修复 `had_selected` 判定，`api_automation_save()` 写入失败回滚并锁定 `secrets.json` `0o600` 权限；更新 `test_distribution.py` 与构建清单校验 `NATIVE-MANIFEST.json` 非空 `sha256` 映射。

## 1.6.7 — 2026-12-09

- **修复 Windows 自动更新延迟替换失效并全面加固云端 Windows 7×24 无人值守闭环**（`core/updater.py`、`core/migration.py`、`core/paths.py`、`app.py`、`web_engine.py`、`start_*.bat`）：
  - **修复 Windows 无锁延迟更新变量赋值缺陷**：修正 `apply_update()` 在 `must_defer` 阶段将暂存计划写入局部变量 `plan_path` 导致 `swap_plan_path` 恒为空、无法拉起 PowerShell 外部替换器的问题；同步修复替换脚本中将 `socks5://` 代理错传给 `pip` 与未检查 `$pipProc.ExitCode` 的隐性缺陷，并对 `/api/status` 轮询的程序目录写权限检查启用内存 TTL 缓存以消除高频磁盘临时文件写删。
  - **自动更新窗口与并发安全加固**：`AutoUpdateScheduler._is_schedule_imminent()` 纳入群聊发言近期预约与时段避让，下载/安装结束后重启前及 `gui.py` 异步更新回调均执行二次判忙，忙碌或临近调度时安全顺延并在空闲 tick 自动补重启。
  - **升级 Windows 云服务器开箱自启与浏览器适配**：新增 `--install-browser --if-missing` 与 `--adapt-cloud/--import-data --headless`，清理未监听本地回环代理时改为显式写入 `web_proxy: direct` 避免扫描无关端口；新增 `Run-Headless-Service.bat` 与 `Install-AutoStart-Task.ps1`（默认系统开机 30 秒后无需 RDP 登录即无头自启、通过 `ExecutionTimeLimit=PT0S` 解除 72 小时强杀限制并开启失败自动重启，兼容 `/logon`），修复 `Start-GUI.bat` 误以 `--doctor` 触发重下，批处理在 `CHECKIN_NO_BROWSER=1` 下自动跳过 `pause`；修复 `_has_chromium()` 识别 `chromium_headless_shell-*` 及 `resolve_chromium_launch_options()` 跨缓存路径歧义；迁移会话写入 `.session.applied.bak` 至多重试 2 次并在 `is_logged_in()` 验证成功后清理，防止慢 IO 导致免扫码凭据丢失。
- **修复全链路调度、并发互锁、语料分类与通知/历史可靠性细节**（`checkin.py`、`core/messager.py`、`gui.py`、`static/corpus.js`、`core/history.py`、`core/notifications.py`）：
  - 修复 `maybe_auto_recheck()` 直接覆盖原 `retry_map` 导致同轮不可补查失败项被吞掉的问题，抽离 `_merge_unresolved_retry_map()` 完整保留未成功项；修复 `/api/cloud/export` 与 `/api/cloud/diagnose` 长时间运行未占 `_reserve` 并发锁的问题，补齐账号改名/删除/导入后的配置状态缓存主动失效及 `.session.applied.bak` 同步清理。
  - 修复 `MessagerService` `auto_resume_messager` 未拦截跨日陈旧断点及误拒混合任务即时余量段的问题、`resolve_next_scheme_reservation()` 单次预约 `claimed_date` 判重与无锚点边界落穿、只读 `summary()` 未核对空闲锁误报 `active=True`、`caller_visible_ok` 在手动触发时被 `web_headless` 覆盖以及跨进程账号锁冲突改为短让步重试；修复 `corpus.js` 扫描全分类导致单句分类误切顺序模式；为 `core/history.py` CSV 写入加线程锁与 `PermissionError` 重试；增强 `core/notifications.py` 支持配置的 HTTP/SOCKS5 `web_proxy` 并在传输失败时自动回落直连不泄密。
- **修复无头扫码二维码一直转圈及跨平台代理与更新构建兼容性**（`web_engine.py`、`static/app.js`、`core/proxy.py`、`core/updater.py`）：
  - 适配 Telegram Web K 新版 CSS Modules 登录页结构（`_qrContainer_*` / `_qrCanvas_*` / `#auth-pages` / `body.has-auth-pages`），在仅显示 `.preloader` 转圈期间区分加载态不截转圈图且不误点切换按钮，超过 40 秒未出码自动刷新重试，并在二维码画布就绪后通过离屏纯白静区画布直接提取高对比度 PNG；同步扩充 `SEL_AUTH` 缩短未登录判定等待并支持弹窗框内实时展示阶段提示。
  - 修复 `core/proxy.py` `_ExplicitProxyHandler` 在系统或环境配置 `no_proxy=127.0.0.1` 时绕过显式候选代理的问题，以及 `core/updater.py` 对 Windows 8.3 短路径 `app_root_dir()` 未 `.resolve()` 导致延迟替换判定失败和跨平台 CI 单元测试兼容性问题；修复前端访问令牌验证提交期间旧轮询 401 滞后返回误清已保存令牌的竞态及表单重提交解锁时序。

## 1.6.6 — 2026-12-08

- **彻底解决云端自动更新文件占用失败与下载极慢两大痛点**（`core/proxy.py`、`core/updater.py`、`gui.py`、`app.py`、`checkin.py`、`static/automation.js`、`static/app.js`、`tools/build_portable.py`）：
  - **Windows 退出后无锁外部替换器与增量差量更新**：Windows 独立运行包或运行中文件被进程句柄锁定时，先将 SHA-256 有变化的差异文件与 `swap-plan.json` 暂存至 `data/upgrade_staging/`，在主进程排空 HTTP 连接并释放全部锁后拉起脱离程序目录的 UTF-8-BOM PowerShell 5.1 外部替换器，等待旧进程彻底退出再执行 25 次退避重试与 `[NullString]::Value` 原子替换（含 `.upgrade_trash` 同盘挪走兜底与失败完整回滚），写无 BOM 状态 JSON 并清理 `_MEIPASS*`/`_PYI_*` 环境变量拉起新进程；Linux/macOS `.tar.gz` 构建启用 `dereference=True` 消除符号链接覆盖冲突。
  - **代理优先智能加速下载与实时可控进度**：新增统一代理模块 `core/proxy.py`，按 `auto_update.proxy` → `web_proxy` → 系统/环境变量代理 → 常见本地代理端口（`7890, 7897, 10809, 10808, 7891, 2081, 2080, 1080`）优先级并发探测（内置纯标准库 RFC 1928 SOCKS5 / RFC 1929 认证及 TLS 校验），失败再回退直连（仅代理故障码 `407/502/503/504` 与传输异常回退，不掩盖目标真实错误）；新增 `256 KB` 分块平滑速率/ETA/通道展示及 `/api/update/cancel` 下载中止。
- **全量代码审查、死代码清理与全栈稳定性加固**（`core/messager.py`、`web_engine.py`、`core/config.py`、`core/diagnostics.py`、`static/*.js`、`static/app.css`、`deploy/`、`tools/`）：
  - **群聊发言与浏览器内核精度提升**：修复 `MessagerService` DST 时差计算、`min_count` 布尔类型拦截、多批压缩均匀缩放、损毁状态文件备份、`scheduler_tick` 系统阻塞遗漏与多账号待删隔离及草稿恢复告警全路径捕获；增强 `WebEngine` 编辑态（`.btn-send.edit`）草稿保护、`_parse_wait_seconds` 时钟剥离、`send_text` 回退 Enter 二次防重发、`_disarm_popup_capture` 超时保护与 `HeadlessQrLoginSession` 操作序列化锁。
  - **前端控制台、部署脚本与工具链加固**：基于 `boot_id` + 90 秒上限重构升级重连检测、保留日志滚动条与下载中实时刷新、`allowSoftFail` 软失败隔离、`app.css` 变量与响应式层叠收敛及移动端全选可达；加固 `install-cloud.sh` 回滚/清理、`privacy_check.py` 全追踪文件检查、`publish_release.py` 分页查重及 `fetch_builds.py` 流式下载。

## 1.6.5 — 2026-12-08

- **彻底修复云端自动检查/安装更新与 Windows 多实例共存导致的「账号或任务正在被其他进程使用」严重锁冲突**（`core/locks.py`、`core/updater.py`、`gui.py`、`app.py`）：
  - **根除 Windows 下多实例双绑同端口与 Keep-Alive 阻塞旧进程退出**：修复 Windows 上 `Waitress` 因 `SO_REUSEADDR` 允许多个控制台进程同时绑定 `8577` 端口、以及浏览器 HTTP/1.1 Keep-Alive 长连接导致 `server.close()` 后旧进程永不退出并死死占据文件锁的问题——新增 `gui.lock` 单实例守卫（平滑重启模式下自动等待旧实例彻底释放全部锁后再接管）、重启收尾强制 `Connection: close` 并主动排空关闭活跃客户端通道，将拉起接替进程严格后置到 `shutdown()` 与全部文件锁释放完毕之后；Windows 下自动剥离 PyInstaller 内部 `_MEIPASS` 环境变量、保留可见控制台窗口防变隐形后台幽灵进程、为文件替换增加 Windows 杀软瞬时占用退避重试，并在启动时自动关闭 CMD `QuickEdit` 快速编辑点击挂起陷阱。
  - **解耦更新器文件锁与防抢跑缓冲**：`FileLock` 支持按锁类型定制清晰提示（`updater.lock` 不再误报账号锁文案）；`start_async_update` 与后台 `AutoUpdateScheduler` 共享锁探测并自动合并进度（不再抛 409 锁冲突气泡），新增刚打开 GUI 的 45 秒启动静默缓冲期与定时任务临近 15 分钟防打断守卫，并内置后台定期清理 `.upgrade_trash` 与超期诊断快照。
- **打通并强化云端自动化任务运行全链路闭环**（`checkin.py`、`core/logic.py`、`core/scheduler.py`、`core/messager.py`、`gui.py`、`core/config.py`）：
  - **「发言自动避让 → 主轮签到 → 未发瞬时故障自动补试 → 待核对只读补查 → 汇总推送 → 恢复/联动发言」六步闭环**：新增 `MessagerService.yield_for_checkin()` 实时避让信号，定时签到触发时正在运行的群聊发言在单条消息落盘并恢复草稿后立即让出浏览器与账号锁，签到结束后无缝恢复（根除 90 秒等待超时与账号锁碰撞）；新增 `schedule.auto_retry_failed`（默认开启）与 `collect_unsent_retry_targets()` / `maybe_auto_retry_unsent()`，**严格仅对确凿 0 发送、0 点击（`sent=False`）且非冻结／非禁言／非未登录／非配置错误的瞬时超时或网络抖动会话**冷却后安全补跑一次（绝不重发任何已发或状态不明项）；`DailyScheduler` 与群聊发言定时调度器升级为非阻塞锁自愈重试接管，服务重启后默认自动接续时段内未完成发言（`auto_resume_messager` 默认开启）。
- **深度优化低配 Windows / Linux 云服务器运行性能并进一步简化自动化配置页面**（`core/migration.py`、`web_engine.py`、`core/diagnostics.py`、`gui.py`、`static/automation.js`、`static/app.js`、`static/views.js`、`static/app.css`）：
  - **低配云主机轻量省资源内核与零重复解析待机优化**：新增 `low_resource_mode`（无头或低内存／双核及以下云主机默认自动开启）与跨平台 `build_chromium_launch_args()`，在 Windows 与 Linux 云端统一禁用高内存软光栅 GPU、禁止群聊音视频与动态贴纸自动解码播放、关闭后台扩展与组件更新、限制渲染子进程数与磁盘媒体缓存上限（`≤ 40 MB`）、注入 `reduced_motion='reduce'` 抑制复杂重绘动画，并禁用 Windows RDP 断开／锁屏后的后台窗口降频节流；控制台新增基于文件 `(mtime_ns, size)` 的配置与状态内存快照缓存、直查登录标记免实例化 `WebEngine` 及低配主机 Waitress 线程池收敛，大幅降低待机 CPU 与磁盘 I/O。
  - **重构简化「定时与微信通知」页面**：新增直观的 6 步「云端任务全链路闭环」实时状态条与**「一键套用低配云端推荐配置」**按钮，合并精简时间／时区双列布局、紧凑运行状态栏及跨平台权限修复提示，并新增底部浮动未保存提示栏随手保存。

## 1.6.4 — 2026-12-08

- **彻底修复云端发言不按预约方案时间发送与消息无法自动删除两大核心问题**（`core/messager.py`、`web_engine.py`、`gui.py`、`checkin.py`、`static/workbench.js`）：
  - **重构发言定时预约与签到联动调度机制**：修复发言方案同时开启「加入签到流程（`join_checkin`）」与「方案预约（`once`/`daily`/`weekly`）」或「指定时间段（`windows_enabled`）」时，在非预约日或预约窗口外随签到结束提前抢跑发送的问题——凡配置方案预约或时间段的任务严格按预约日期与设定时段准点触发；升级 `scheduler_tick` 为 5 秒巡检并新增「到点认领 + 按账号自动排队 + 空闲自动出队」机制（根除同账号多预约任务同时间窗重叠或恰逢签到忙碌导致的过窗漏发），并为 `auto_resume_messager` 增加时段边界守卫防止跨时段盲目续发；首页关联发言卡片同步展示精准预约时间徽章（如 `每日 20:00`）。
  - **修复云服务器无头环境下发出消息无法删除**：修复 Telegram Web K 超级群/论坛群 `4294967296 + mid` 内部偏移 ID 在 URL Hash 跳转（`#peer?message=`）时未转换为短服务器 ID，以及无头慢网络下空 `.bubbles-inner` 尚未渲染历史切片即被误判为 `already_gone` 导致待删记录被静默清空的缺陷；全面兼容 Web K 2.0 字体连字删除图标（`<span class="tgico">delete</span>`）、快捷键后缀、异步权限菜单与确认弹窗渲染、含网页链接预览缩略图（`.webpage`）的纯文本消息、瞬时居中滚动及合成右键菜单事件退避重试，并在慢网络发信后增加短轮询补齐正式 `official_mid` 捕获。
- **加固多账号并发发言隔离、新增工作台多选群聊批量补签，并简化定时通知与云端自动更新体验**（`core/messager.py`、`core/runner.py`、`core/updater.py`、`gui.py`、`static/workbench.js`、`static/automation.js`、`static/messager.js`、`static/app.js`、`static/app.css`）：
  - **多账号并发发言无阻塞加固**：将 `_browser_slot` 的 `round.lock` 占用超时与并发槽位排队等待解耦（排队期间实时显示并发槽位进度并支持秒级暂停/停止响应），缩小 `_launch_slot` 粒度仅包裹浏览器进程拉起；单账号会话扫描与目标群只读预检按账号锁隔离，不再阻塞或打断其他正在发言的账号；空闲账号的到期遗留待删消息支持独立清理而不受长跑发言账号阻塞；修复多账号并发时前端倒计时刷新与新建空白草稿智能切换空闲账号。
  - **新增工作台多选群聊跨账号批量补签与补查**：签到工作台会话列表新增全选、单行勾选与「勾选未完成」快捷操作，支持跨同账号/多账号自由多选群聊发起**批量补签**（带按账号分组目标预览、可选微信汇总通知及已发未确认项防重发提醒）或一键**批量只读补查**（后端 `/api/checkin_now` 与 `/api/recheck` 同步开放严格校验的 `chats_by_account` 批量范围控制）。
  - **简化「定时与通知」页面并升级云端一键更新闭环**：将低频容错与并发上限收敛入带实时摘要的折叠高级面板，首屏聚焦每日时间、时区、账号范围与 Server酱通知；云端更新升级为**后台异步非阻塞下载（防反向代理 504 超时）+ 实时字节级进度条 + Release Notes 折叠预览 + 全平台平滑自重启**（突破仅 `systemd` 可自动重启的限制，在 Windows 云服务器及非 `systemd` 独立进程下同样支持网页一键安装并平滑拉起新进程无缝重连刷新）。

## 1.6.3 — 2026-12-07

- **重构群聊发言语料分类为四大短句主题并优化顺序策略**（`static/corpus.js`、`static/messager.js`、`static/app.js`）：
  - 移除旧版 8 个长句话题分类定义，重构为 **冷笑话（`cold_joke`）、心灵鸡汤（`soup`）、段子（`skit`）、中文社区网络梗（`meme`）** 四大短句分类并新增 `resolveCorpusCategories()` 动态兼容本地扩展分类（公开源码继续保持零预置语料句子，仅从本机忽略的 `data/local-corpus.json` 按需加载）；单句独立短语料生成时默认保持随机洗牌防重顺序，仅多句连贯段落或「长文拆句」自动切换顺序发送。
- **全面优化云端迁移包体积与跨平台云端自动化全链路流程**（`core/migration.py`、`core/diagnostics.py`、`web_engine.py`、`app.py`、`gui.py`、`static/automation.js`、`static/app.js`、`deploy/install-cloud.sh`）：
  - **云端迁移包瘦身、去重与并行加速**：离线会话提取升级为有界并发（多账号导出提速 2–3 倍），引用图片按内容 SHA-256 自动合并去重且仅打包实际被引用的图片，自动剥离 `state.json` 临时对话列表大缓存、冗余 `.bak` 备份以及 `messager-state.json` 已结束任务中的重复语料大数组（保留 `interrupted` 可断点续发快照），启用最高压缩率并新增 `--no-history` / Web「附带历史记录 CSV」开关与 `--inspect-bundle` 只读完整性预检。
  - **单内核浏览器智能复用与开箱即用云端打包器**：新增 `detect_installed_browsers()` 与 `resolve_chromium_launch_options()`，完美支持仅装轻量无头壳（`--install-browser --only-shell`，无桌面 Linux 云端立省约 200 MB 下载与 400 MB+ 磁盘）或仅装单内核完整版（`--install-browser --no-shell`，桌面与无头共用单内核，省去约 120 MB 重复无头壳）；新增 `--pack-cloud-ready` 一键生成纯净无锁、零缓存、自带启动自适配与 Windows 登录自启注册脚本的云端开箱即用包（默认轻量包体积缩减超 85%）。
  - **全平台环境自适应与 Linux 一键部署闭环**：新增 `adapt_config_for_host()` 与 `--adapt-cloud`（覆盖 Windows 与 Linux 云主机，自动剥离未监听的旧桌面本地回环代理、不可用浏览器渠道、无桌面启用无头模式并按低配主机物理内存自动收敛安全并发上限防 OOM）；`deploy/install-cloud.sh` 默认采用 `--only-shell` 极速安装，新增 `--swap <MB>` 低内存自动建 Swap、`--doctor --browser --network` 全检、`OOMScoreAdjust` 守护及服务启动后本地 HTTP `/api/status` 握手验收摘要；控制台自检面板同步展示账号登录态、待注入离线会话与智能调优建议。

## 1.6.2 — 2026-12-07

- **新增无头云服务器「网页端远程扫码登录 + 两步验证（2FA）」、迁移包网页一键导入与环境自检**（`web_engine.py`、`gui.py`、`core/diagnostics.py`、`app.py`、`static/app.js`、`static/automation.js`、`static/views.js`、`static/workbench.js`、`static/app.css`）：
  - 新增 `HeadlessQrLoginSession` 与 `/api/web_login`（`mode=qr|window|auto`）、`/api/web_login/state`、`/api/web_login/password`：在没有 X11/VNC 桌面的 Linux 云服务器上，直接在网页控制台即可实时获取 Telegram 二维码完成扫码授权，并在开启 Cloud Password 时在网页端直接完成 2FA 两步验证与错误重试；桌面端亦可一键切换独立浏览器窗口扫码。
  - 新增 `POST /api/cloud/import`（提升上传上限至 32 MB、导入时自动保留非回环监听下的原有 `gui_token`）及空状态页／定时通知页的「导入云端迁移数据包」上传交互，免去云端手动 `scp` 与命令行导入。
  - 扩展 `core/diagnostics.py` 与 `POST /api/cloud/diagnose` / `--doctor --browser --network`，在控制台一键体检网页资源、数据目录、时区、无头 Chromium 启动、Telegram Web 网络延迟、磁盘与内存余量、`systemd` 托管及程序目录可写状态；新增 `--status` CLI 命令实现秒级本地状态巡检。
- **修复多项云服务器部署权限、并发 OOM、跨平台迁移与访问令牌体验问题**（`deploy/install-cloud.sh`、`deploy/*.service`、`core/updater.py`、`core/runner.py`、`core/paths.py`、`core/migration.py`、`tools/package_release.py`、`tools/build_portable.py`、`gui.html`、`static/core.js`、`static/app.js`）：
  - 修复 `deploy/install-cloud.sh` 将安装目录属主设为 `root:root` 导致 `systemd` 普通用户无法执行在线原地自动更新的问题，将默认监听端口与地址统一为安全的回环 `127.0.0.1:8577`（新增 `--public` 与 `--with-token`），显式注入 `PLAYWRIGHT_BROWSERS_PATH` 并缩短服务重启延迟为 3 秒；`core/updater.py` 新增程序目录写权限前置预检与可读提示。
  - 在 `core/runner.py` 新增 `_WORKER_SEM` 并发浏览器槽位信号量（复用 `messager_max_concurrency`）并保障 `engine.close()` 幂等释放，防止多账号同发导致低配云主机 OOM；新增 `resolve_image_path()` 修复 Windows 反斜杠图片路径在 Linux 报错，导出迁移包自动收集外部图片并适配缺失系统 Chrome 渠道与二次导入覆盖旧失效会话（清理旧 `IndexedDB` 并清空覆盖 `localStorage`）；源码及便携打包强制将 `.sh`/`.service` 转换为 LF 换行。
  - 优化远程网页访问令牌体验：支持持久化记住令牌（不再关闭页面即重输）、提交前校验并弹窗内报错、URL `#token=` 一次性导入并支持同页 `hashchange` 即刻洗白地址栏、顶栏新增「锁定工作台」按钮；`systemd` 下应用在线更新后触发平滑重连提示并按新版本自动刷新界面。

## 1.6.1 — 2026-12-07

- **彻底移除源码与发布历史中的预置发言语料并支持本地私有按需加载**（`static/corpus.js`、`core/messager.py`、`static/messager.js`、`static/app.js`、`tools/privacy_check.py`）：
  - 公开源码 `static/corpus.js` 不再内置任何发言句子，仅保留 `splitCoherentText` 长文拆句与通用去重算法；群聊发言界面默认提供手动输入、长文拆句、去重清理与 `.txt` 导入。
  - 新增 `core/messager.load_local_corpus()`，仅当本机被 `.gitignore` 忽略的 `data/local-corpus.json` 存在时才在本地工作台动态加载分类语料并启用「生成连贯语料 / 换一批 / 补齐语料」按钮；同步强化 `tools/privacy_check.py --history`，将本地私有语料与 `data/messager.json` 全量纳入工作区及 Git 全历史对象黑名单拦截。
- **支持无语料云端账号迁移包导出与 Windows 云端部署指引**（`core/migration.py`、`app.py`、`gui.py`、`static/automation.js`、`static/app.js`、`docs/CLOUD.md`）：
  - 新增 `app.py --export-data <路径> --no-messager` 与 `/api/cloud/export?include_messager=0|1`（Web 界面默认不附带发言预设与语料，且 `data/local-corpus.json` 永不被导出），方便只把已保存账号登录态（`localStorage`）、签到配置与密钥安全迁移至 Windows / Linux 云服务器。

## 1.6.0 — 2026-12-06

- **实现群聊多账号真正并行独立发言与并发调度管控**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/workbench.js`、`static/app.js`、`static/app.css`、`checkin.py`）：
  - `MessagerService` 运行状态从单一全局槽位升级为基于账号键的多槽位模型（`runs` + per-account `_ctxs` / `_pending_queues` / `<account>.msg.lock`），彻底解除原先全局只允许一个账号运行及批间占用 `round.lock` 的阻塞，不同账号可真正并发执行、同账号保持自动排队、跨账号预约同刻同时拉起、各账号独立支持 `pause` / `resume` / `stop` / `continue_unfinished`（`__all__` 控制全部），批间长休自动释放浏览器并发槽位（`messager_max_concurrency` 默认 `3`，范围 `1–10`）并错峰启动 Chromium，联动等待升级为 `wait_all_done()`。
  - 前端「群聊发言」、「签到工作台」关联任务与顶栏横幅支持多账号并行总览卡片（全部暂停／全部停止）与单账号独立控制按钮；切换到空闲账号时可随时编辑并立即并发启动。
- **新增安全自动更新系统与无缝重启机制**（`core/updater.py`、`gui.py`、`checkin.py`、`app.py`、`static/automation.js`、`deploy/*.service`）：
  - 支持定时检查 GitHub Releases 最新正式版（直连优先 + 代理回退）与空闲时自动校验更新，强校验 `.sha256` 及 `NATIVE-MANIFEST.json`（独立包）／`MANIFEST.json`（源码包）全部文件哈希，拦截路径穿越与符号链接，原子替换并清理废弃源码文件且**严格保护** `config.yaml`、`state.json*`、`data/`、`history/` 等用户数据目录零覆盖，支持更新失败自动回滚及 systemd（`Restart=always`）下平滑退出自拉起。
- **实现跨平台云端迁移与一键自动化部署，并加固无人值守稳定性**（`core/migration.py`、`web_engine.py`、`core/notifications.py`、`core/config.py`、`core/logic.py`、`core/storage.py`、`deploy/install-cloud.sh`）：
  - 新增 `--export-data` / `--import-data` 与 Web「导出云端迁移数据包」，完全离线拦截提取账号 `localStorage`、`config.yaml`、`data/messager.json` 自定义语料与预设、`data/secrets.json` 与历史记录；导入时验证清单哈希并在 Linux 自动清除 `msedge` 等桌面渠道及不可达本地回环代理，新主机启动 `WebEngine` 自动无网注入恢复登录态免重扫，扩展 `atomic_write` 支持安全写入图片等二进制资产。
  - 新增定时签到未确认且符合条件会话的延迟自动只读补查（`schedule.auto_recheck`、`collect_recheck_targets()`、`maybe_auto_recheck()`）、重启后按 `schedule.auto_resume_messager` 自动接续中断发言任务、群聊发言风控熔断／异常经 Server酱 推送告警（`notifications.messager_alerts`）、Linux 无头 Chromium 启动稳定性参数与缺省渠道回退，以及 `deploy/install-cloud.sh` Linux x64/ARM64 一键安装、依赖配置与自动导入迁移脚本。

## 1.5.3 — 2026-12-06

- **修复首页「签到工作台」关联发言任务点击暂停无效并实现局部无损刷新**（`static/app.js`、`static/workbench.js`、`static/messager.js`、`core/messager.py`）：
  - `/api/status` 轮询拆分为结构签名对比与关联发言卡片局部对比更新（`overviewStructuralSig` + `syncLinkedMessagerDom` / `patchBannerHtml`），剥离 `phase`、剩余秒数、预计完成时间等秒级易变字段，仅在按钮状态实际切换时更新操作按钮 DOM，彻底解决点击「暂停」被每 1 秒整页重绘吞掉事件的问题；同步暴露 `pause_requested` 状态并在休眠与让步等待中将取消检测步长缩短至 `0.15` 秒，点击暂停立即展示「正在暂停」与取消恢复入口，工作台关联行亦支持直接点击「继续剩余 N 条」与实时阶段提示，同时修复 `320px` 窄屏多按钮操作区换行溢出。
- **清理早期旧版内置语料、大幅扩充至 3,945 条并消除大目标低语料重复**（`static/corpus.js`、`static/messager.js`、`static/app.js`、`core/messager.py`）：
  - 移除 `v1.4.3` 早期 260/300 条及首批 `BASE_DAILY_STORY_BLOCKS`（600 条）旧语料，扩充为 `8` 大分类（日常寒暄、职场科技、美食分享、休闲娱乐、心情氛围、运动健康、居家生活、出行见闻）共 `789` 组、`3,945` 条互不重复 `≥ 6` 汉字连贯短句；前后端 `MAX_MESSAGES_POOL` 提升至 `5000`、`MAX_RECENT_TEXTS` 提升至 `3000`，`MessageDeck` 在随机模式下自动保持唯一顺序去重；新增 `isLegacySeedCorpus()` 旧版语料自动替换、高目标低语料循环重复倍数告警及一键「补齐不重复语料至 N 条」功能（「换一批」不再被旧语料条数锁定，自动取 `max(当前唯一条数, 计划总条数)`）。
- **顶栏主题改为「日 / 夜」双按钮切换、高对比度稳态选字与全端交互打磨**（`gui.html`、`static/app.css`、`static/app.js`、`static/views.js`、`static/core.js`）：
  - 顶栏「外观」下拉选择框替换为直观的「日 / 夜」分段切换按钮（同步 `aria-pressed`、自动响应系统配色及持久化）；大幅提升浅色/暗色主题下 `::selection` 选中对比度（`--selection-bg` / `--selection-ink`），明确分离纯交互控件 `user-select: none` 与文本区 `user-select: text`，并在鼠标按下或存在有效文本选区期间通过 `isPointerDown` / `hasSelectionIn` / `selectionchange` 推迟整页、横幅与日志重绘，消除跨区拖选及松手后选区立刻消失的问题（`inspect` / `stats-drill` 拖选松手亦不误跳转）。
  - 删除发言预设新增二次确认弹窗；右侧会话详情新增「会话 ID」展示与一键复制按钮；所有 `H:MM` 时间输入框失焦与提交自动补零为 `HH:MM`；新增 `Ctrl+S`（`Cmd+S`）快捷保存当前配置/预设与搜索框 `Escape` 一键清空快捷键。

## 1.5.2 — 2026-12-06

- **解耦「整套发言方案预约」与「每日 / 指定时间段定量发送」子任务并新增每周周几启动窗**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`、`static/app.css`）：
  - 整套方案预约独立保存于 `task['reservation']`，通过「预约发言任务」弹窗或预设卡片「预约执行／调整预约」配置**单次（`once`）、每日（`daily`）或每周周几（`weekly`，支持周一至周日多选及工作日／周末／每天快捷选择）**的启动时间窗（`start_time`–`end_time`）与窗内随机启动（`random_start`）；**完全不改动**原方案 `windows_enabled`、`total_count` 与子时段配置；到启动窗自动触发后按方案自身节奏完整跑完，不在预约窗终点强行截断。
  - 启用「每日 / 指定时间段定量发送」明确作为整套方案中特定子时段发言任务（移出易混淆的「单次预约」复选框），每个子时段新增**「数量条件：不少于 X 条」（`min_count`）**——保存与启动前强校验 `count >= min_count` 与时段容量满足条件，晚启动或冷却等待时严禁压缩低于 `min_count`，运行结束若实发不足 `min_count` 则写入 `unmet_conditions` 与运行状态告警。
- **全场景显示发言预设方案预计完成时间**（`core/messager.py`、`static/messager.js`、`static/app.js`、`static/workbench.js`）：
  - 新增 `estimate_segment_seconds()` / `estimate_scheme_completion()`（前后端同口径对齐批内间隔、批间休息、浏览器与发信开销、子时段跨度及自动撤回延时）：在**已保存预设卡片、顶部预约排队栏、预约弹窗实时预览、方案预检区、启动确认弹窗、运行状态卡片及签到工作台关联任务列表**同步展示预计总耗时与预计完成时间。

## 1.5.1 — 2026-12-06

- 优化**瞬时闪现反馈与静默群秒删场景的消息捕获与结果判定**（`web_engine.py`、`core/runner.py`、`core/logic.py`）：
  - 升级 `_IN_COLLECT_JS` 与 `watch_new_incoming()`：对已脱离 DOM 的瞬时气泡跳过 `checkVisibility()` 误过滤，非破坏式合并 `MutationObserver` 记录（不因 `removedNodes` 抹除已采集正文、按钮与引用 ID）并标注 `removed` / `replyDeleted`；`_track_sent_mid()` 在群聊我方指令被群管秒删或伴随静默删除提示且已出现对应反馈时快速收口；将我方删帖近邻无插队结果、引用已删消息的结果及临时 ID 明确结果纳入归属判定，同时排除删帖提示文本误入反馈正文。
  - 修复 `pick_result_reply()` 全局/默认规则对非泛化明确结果词的优先级；完善弹窗 Toast 顺序读取与仅按钮消息初始文本基线回退；兼容超级群/论坛群消息 ID `+4294967296` 偏移查找并支持跳转点击后无回执平滑返底；`_execute_group_actions()` 在动作间隔等待后刷新游标并保证待确认兜底观察预算；运行期 `ACTIVITY` / `PROBE` 状态读取新增 `RLock` (`ui_snapshot()`) 防并发迭代竞态。
- 优化**群聊发言预约免填发送条数与调度细节**（`core/messager.py`、`static/messager.js`、`static/app.js`、`static/core.js`）：
  - 移除「预约发言任务」弹窗中的发送条数输入框，改为显示只读方案条数摘要（`#reserve-preset-meta`）并自动沿用所选方案 `total_count` 或对应时段 `count`（遇短时段按最小句间间隔安全收口且不覆写原方案总条数）；多时段方案支持选定单个时段或「全部时段（`__all__`）」统一设定并保留其余既有配置，同时支持在顶部预约队列直接点击「调整预约」及输入框 `H:MM` 自动补零。
  - 修复取消冲突预约或预设改名被 `manual` 时段 30 分钟间隔死锁的问题；放宽 `scheduler_tick()` 对轻度轮询延迟的平滑窗口收敛，完善断点续发游标（`task_cursors`）、`save_tasks` / `rename_account` / 账本异步风险收尾、非 `send_error` 风险前写回发送账本与待删列表，以及草稿警告异常处理顺序。
- 完成**全仓代码深度审计与工程细节修复**（`gui.py`、`core/state.py`、`core/config.py`、`static/*.js`、`static/app.css`、`tools/*.py`）：
  - 修复 `gui.py` 删号/清理调度范围、`api_messager_probe` 异步任务锁释放、`core/state.py` `prune_state` 空 `groups` 兼容与 `core/config.py` 话题名/主群校验边界。
  - 前端补充未保存发言草稿整站导航拦截与预约前同步提示、表单防重复提交、下载 `401` 鉴权引导、运行中状态自动同步、日志表单实时读取与移动端多处响应式布局优化；工具脚本补齐 `fetch_builds.py` 导入、`maintenance.py` 运行锁保护、`build_portable.py` 路径校验与 `privacy_check.py` 匿名夹具豁免。

## 1.5.0 — 2026-12-05

- 新增**群聊发言按开始／结束时间预约执行与严格收口机制**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`、`static/app.css`）：
  - 新增 `POST /api/messager/reserve`、单次预约模式（`schedule_mode='once'`）与每日定时模式（`schedule_mode='daily'`），支持通过「预约发言任务」弹窗或预设卡片「预约执行／调整预约」设定 `start_time` 与 `end_time`（含时段卡并列「单次预约」复选框）；顶部实时渲染 `#messager-reservations-bar` 展示近期预约队列并支持一键「取消预约」。
  - `scheduler_tick()` 同时调度 `daily` 与 `once`（执行完成、错过或过期后自动将 `once` 复位为 `manual` 并保留 `daily_runs` 审计记录）；`_sleep_cancellable()`、`_sleep_rest_with_cleanup()` 与 `_run_loop()` 均传入 `deadline_ts`/`window_end_ts`，确保批内间隔、批间休息、慢速模式冷却与重连等待到达结束时间即严格截断停发。
- 新增**预设方案命名管理**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`）：
  - 新增 `suggest_scheme_name()` / `suggestMessagerName()` 按账号、群名、话题与主要时段生成语义化默认名称，表单支持「自动命名」与「另存为新方案」，预设卡片新增「改名」按钮与 `POST /api/messager/presets/rename` 弹窗接口。
- 扩充**内置日常语料库并新增跨轮防重机制**（`static/corpus.js`、`static/messager.js`、`core/messager.py`）：
  - 内置语料从 `120` 组（`600` 条）扩充至 **`458` 组共 `2,290` 条**五大分类唯一中文短句（日常寒暄、职场科技、美食分享、休闲娱乐、心情氛围），语料区支持分类选择、标点归一化去重及「换一批」优先避开当前已选语句；`MessageDeck` 与发送账本新增 `recent_sent_texts`（保留最近 `600` 条）与 `task_cursors` 顺序游标，防止多日或跨轮发言重复撞句。
- 完成**全量代码审查与前后端稳定性／功能缺失修复**：
  - **并发与进程锁（`core/messager.py`、`gui.py`、`checkin.py`）**：引入 `data/locks/messager-run.lock` 避免多端误将活动发言态判为 `interrupted`；`load_runtime_state()` 按文件 `mtime_ns` 增量合并外部状态；`wait_until_idle_slot()` 默认等待延长至 `90.0` 秒并修复 `_submit_scheduled` / `bot_loop` 抢占问题；非 `catch_up` 模式下今日终态失败/取消签到不再阻塞发言 30 分钟；`pause()` 禁止误停待删清理且调度器按退避后台清理过期遗留 `pending_deletes`；`_safe_cfg()` 捕获 `(Exception, SystemExit)` 防止配置损坏拉垮后台线程；`rename_account()` / `remove_account()` 同步更新待发队列；`probe_target()` 新增 `caller_reserved` 消除与 `_reserve('scan', scanning=True)` 的锁竞态。
  - **引擎解析与交互兼容（`web_engine.py`、`core/runner.py`）**：新增 `_is_int_peer()` 严格识别 ASCII 整数 peer；重写 `_parse_wait_seconds()` 剥离 `at/until/在 HH:MM(:SS)` 墙上时间后精确提取中英文及复合风控倒计时（如 `30秒后`、`2m 30s`）；`send_image` 增加常见图片后缀校验并补充 `.btn-menu-item:has(.tgico-image)` 兜底；`_list_folders_raw` / `_open_folder` 兼容 `.folders-sidebar`；4 处全选快捷键统一为 `ControlOrMeta+a`；`core/runner.py` 修复 `message` 取值 `None` 穿透。
  - **配置校验、日志锁与前端体验（`core/config.py`、`core/log.py`、`core/storage.py`、`gui.py`、`static/app.js`、`static/workbench.js`、`tools/privacy_check.py`）**：新增非退出 `read_config()`；`validate_config()` 拦截 `message: null` 或空列表 `[]`；`_SafeRotatingFileHandler` 捕获 Windows 日志并发轮转锁冲突，`storage.py` 重试次数提至 `12` 次；`api_recheck` 与工作台放宽为核验今日 `confirm != 'success'` 的合格项；`gui.py` 补充 `/api/*` `HTTPException` JSON 统一响应与 `topic_chat` 正则校验；前端修复组合输入（IME）或输入焦点期间 `syncMessagerRuntime()` 整页重绘丢失焦点、修复 `messager-rename-form` 隐藏域 `name="id"` DOM 属性遮蔽，并修复 `toggle-messager-daily` 未同步更新 `schedule_mode` 的缺陷；`privacy_check.py --history` 增加异常 Git 对象头保护。

## 1.4.8 — 2026-12-04

- 完善**网页底部同步、历史回溯复位与实机健壮性**（`web_engine.py`、`core/runner.py`、`core/config.py`、`checkin.py`）：
  - 优化 `_LATEST_VIEW_JS` 与 `_scroll_chat_bottom()`：过滤处于 `.backwards` 退出动画的加载节点，在空历史或 `#@username` 初次打开持续转圈时主动点击可见会话行唤醒并在无未读空会话场景下平滑收敛，避免 18 秒误判超时；`collect_feedback_history()` 向上翻页补查结束后在 `finally` 中自动复位至底部最新视图。
  - 修复 `_probe_account()` 在 `engine.close()` 抛出异常时 `finally` 日志引用未定义 `name` 触发 `NameError` 的隐患；`normalize_config()` 与 `validate_messager_task()` 统一清洗 `topic` 中的私有区图标字形（`clean_title()`）；主循环联动退出等待同时检查 `_pending_queue` 防止竞态漏发。
- 修复**群聊发言断点清理状态保持、鉴权实例探测与前端动态限额联动**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`、`static/views.js`、`docs/CONFIGURATION.md`）：
  - 修复 `cleanup_pending_deletes()` 在手动停止、异常中断或熔断且仍有剩余待发条数时误将状态覆写为 `completed`、导致「继续发送剩余 N 条」按钮消失的缺陷，改为保留原状态与 `risk_error` 以便先清待删再断点续发；`continue` 请求透传「显示浏览器」选项。
  - 完善 `_probe_existing_gui()` 对开启访问令牌实例的 HTTP `401` 识别并收口 `_collect_log_records()` 多行块上限（`100` 行）；前端提取 `mergeMessagerRuntime()` 统一合并运行态、将时段上限提示/拆句/导入截断改为动态跟随配置护栏、在弹窗关闭时重置 `pendingStartPresetId`，并修复全局「回复等待秒数」可正常清空覆盖的问题；修正仅按钮默认匹配说明文案。

## 1.4.7 — 2026-12-03

- 修复**自动撤回弹层遮罩拦截输入框与定时撤回细节缺陷**（`web_engine.py`、`core/messager.py`）：
  - 新增 `_dismiss_transient_overlays()` 与 `_focus_composer()`：在专注输入框、`preserve_draft()` / `_restore_draft()` 及右键删帖流程前后主动关闭残留的 `.btn-menu-overlay`、`.btn-menu.contextmenu` 与多余删除确认框（绝不触碰 `.danger` 按钮），并增加短超时重聚焦兜底，彻底解决删除菜单残留遮罩导致 `Locator.click: Timeout 30000ms exceeded` 中断问题。
  - 完善 `delete_own_message()`：`finally` 收尾无条件清理 `.btn-menu-overlay` 遮罩；新增 `_safe_click_rechecked()` 在群聊滚动导致常规点击短暂不稳定超时后重新核验八重删除锁并完成点击；多行未发残留文字检测同步升级为归一化全文对比。
- 修复**旧进程/旧缓存 300 条上限混淆、时段总条数联动与已过时段扣减问题**（`gui.py`、`core/messager.py`、`static/messager.js`、`static/app.js`）：
  - `gui.py` 改为先绑定监听端口再开启浏览器与后台调度，若端口已被旧版服务占用则给出明确版本号冲突提示而不误开旧界面；`/api/status` 暴露服务端版本号，`/` 注入 `?v=` 静态资源版本参数且 `/static/*` 附加 `Cache-Control: no-store` 防浏览器长期缓存旧脚本。
  - 修复群聊发言页面中修改时段条数超出当前总条数时直接报错阻塞的问题，改为自动同步抬升计划总条数（`≤ 5000`）；`validate_messager_task()` 支持在时段末尾晚启动时平滑截断剩余容量，并在手动启动弹窗提供默认勾选的「忽略今日已过时间段限制，按分批间隔立即发送全部 N 条（`ignore_windows`）」选项，避免按今日全部配额立即续发时被已过时段扣减条数。
- 完善**断点续发、批边界对齐、批内防重删与界面反馈**（`core/messager.py`、`gui.py`、`static/messager.js`、`static/app.js`）：
  - 新增 `POST /api/messager/continue` 与 `MessagerService.continue_unfinished()`：任务手动停止、异常失败或重启中断后（`0 < sent_count < total_count`）支持在运行卡片一键「继续发送剩余 N 条」无缝衔接已发进度与顺序语料。
  - 为 `MessageDeck` 增加 `rewind()` 栈保证发送前瞬时重试不丢句/不跳句；`_send_batch()` 对齐 `batch_size` 边界并禁止在打开的浏览器与 `round.lock` 内睡眠 `rest_break`；批内 `not_in_view` 待删消息同批仅尝试一次，批末草稿恢复后对 `≤ 15s` 到期消息就地撤回减少冷启次数；`cleanup_pending_deletes()` 改为累加既有 `deleted_count`。
  - 新增已载入预设「修改未保存」提示、语料库「清空」快捷按钮及异常/中断全局工作台横幅提醒。

## 1.4.6 — 2026-12-03

- 大幅提升**群聊发言抗中断稳定性并对齐 Telegram 官方风控**（`core/messager.py`、`web_engine.py`）：
  - 消除实机常见误中断：网络波动仅捕获临时消息 ID 或输入框已清空的不确定提交时，不再触发 `halted_risk`，改记为已发送并在自动删除中安全标记 `no_server_mid` 跳过删帖；`_best_effort_align_bottom()` 为 `_scroll_chat_bottom()` 增加限时容错兜底，`open_chat` 阶段遇非歧义 `TopicSelectionError`、`4.0s` 直达话题定位或瞬时异常（最多 `8` 次重试）自动重连续跑；到达时间段终点平稳收敛为 `completed` 并衔接下个时段。
  - 风控机制明确对齐 **Telegram 官方规则**：`detect_send_restriction()` 细化 `official_risk` / `subkind` / `wait_seconds`；遇群聊慢速模式（`slow_mode`）自动等待冷却结束（`+2` 秒）并续发；遇官方短时 `FLOOD_WAIT`（`≤ 90s`）首次自动退避（`+6–12s` 随机抖动）一次后恢复，长时或连续 `FLOOD_WAIT`、`PEER_FLOOD` 与账号冻结（`FROZEN`）立即熔断保护。
  - 优化删除正文字纹提取（`_PREPARE_DELETE_BUBBLE_JS` 剥离论坛回复头、表情反应与时间角标并延长消失确认窗口至 `5.5s`）。
- 提高**发言数量与内置语料库上限**（`core/messager.py`、`static/messager.js`、`static/corpus.js`、`static/app.js`）：
  - 计划总条数上限提升至 `5000`、每批发送上限提升至 `500`、候选语料库上限提升至 `2000`；内置日常故事语料扩充至 `120` 组共 `600` 条互不重复长短句，同步移除前端及文档中的「300 条 / 群管理员注意」限制提示并新增官方风控提示。
- 重构**已保存预设顶部默认展示与签到任务联动**（`static/messager.js`、`static/workbench.js`、`static/app.js`、`static/app.css`、`gui.py`、`checkin.py`、`tools/maintenance.py`）：
  - 「已保存的群聊发言方案」置顶显示于「群聊发言」页面上方，打开页面优先默认载入已保存方案，支持选中高亮、今日进度与一键「立即运行 / 加入或移出签到任务」。
  - 支持将群聊发言预设勾选项加入签到任务（`join_checkin`），在「签到工作台」上方独立展示「关联发言任务」列表与「执行待办发言 / 去群聊发言配置」快捷跳转；在工作台整轮/单账号确认弹窗、每日定时服务（`gui.py` / `--schedule`）及 CLI `--run` 签到完成后按序自动串行排队执行今日剩余发言配额（新增 `POST /api/messager/run_checkin_linked` 与 `preset_id` 启动参数）。
  - `tools/maintenance.py` 改为非阻塞获取 `round.lock`，避免与运行中的工作台产生锁冲突。

## 1.4.5 — 2026-12-03

- 修复**群聊定时发言状态一致性与调度健壮性**（`core/messager.py`）：
  - 移除 `save_tasks()` 中引用未定义变量 `name` 的 `pending_deletes` 误过滤代码，防止保存预设时抛出 `NameError`（`remove_account()` 仍正常清理对应账号待删项）。
  - 为 `MessagerService` 增加跨午夜时段的 `quota_date` 归因机制，跨零点窗口（如 `23:30–01:00`）计入激活窗口的锚定日期（`anchor_date`），避免扣减次日配额。
  - 修复 `cleanup_pending_deletes()` 触发清理时保留原有任务文案与规则，为待删短暂失败重试（`attempts < 3`）增加 `5s`/`10s` 指数退避，并保护 `probe_target()`、`_run_delete_pass()`、`_send_batch()` 的 `engine.close()` 异常不掩盖结果与锁释放。
- 强化**发送失败快速识别、弹窗归因与安全删帖回归**（`web_engine.py`）：
  - `_IN_COLLECT_JS` 与 `_track_sent_mid()` 检测 `.bubble.is-out.is-error` 发送失败气泡并清除失败临时 ID，即时抛出 `sent=False`、`uncertain=False` 异常，避免等待 `12` 秒超时误报未确认；`send_text()` 按需初始化弹窗监听器。
  - `detect_send_restriction()` 优先解析具体风控/冻结弹窗文案，防止被通用 `is-error` 文案遮蔽；`delete_own_message()` 跳转历史定位收尾前增加跳回最新视图点击，正文指纹归一化补充过滤变体选择符（`\uFE0E`/`\uFE0F`）。
- 优化**多媒体反馈等待、启动诊断与控制台细节**（`core/runner.py`、`core/diagnostics.py`、`app.py`、`gui.py`、`static/app.js`、`static/views.js`）：
  - `image_text` 与 `image_only` 在 `reply_wait_seconds >= 1` 时同样享有 `8` 秒最短回复观察窗；`_probe_account()` 保护 `engine.close()` 异常。
  - `diagnose()` 调用 `configure_browser_path()` 识别内置浏览器；`--doctor` 与 `--login` 优雅响应 `KeyboardInterrupt`；通知测试接口仅在最近一次成功测试后 30 秒内频控。
  - 修复前端保存配置或删除账号后未同步刷新/映射 `automation` 与 `messager` 状态的问题，修复清空数字输入框被 `Number('')` 静默转为 `0` 的缺陷；结果详情优先展示正式服务器消息 ID。

## 1.4.4 — 2026-12-02

- 升级**连贯日常语料与智能拆句**：
  - 将 [static/corpus.js](static/corpus.js) 重构为 `65` 组上下文连贯的生活化故事段落（共 `325` 条互不重复、每条 `≥ 6` 汉字的日常句），按块连续拼接生成，并在点击「生成连贯语料」后自动切换为「按列表顺序循环」逐句发出，告别零散拼句感。
  - 语料库工具栏新增 **「长文拆句」**（`splitCoherentText`）：支持直接粘贴整段连贯文字按句号/逗号语义拆分并合并过短碎片，自动切为顺序发送模式。
- 新增**发送后定时防误删自动撤回**：
  - **可设定保留时长与多阶段清理**（`core/messager.py`、`gui.py`、`static/messager.js`）：支持开启「发送后定时自动删除已发文字（`5–86400` 秒）」，持久化待删队列并在批内、跨批收尾、批间休息与任务完成后四阶段按时撤回；同步提供 `POST /api/messager/cleanup` 与 `POST /api/messager/clear_deletes` 运行卡片手动清理/忽略入口。
  - **八重防误删安全锁**（`WebEngine.delete_own_message`）：严格要求正整数服务器正式消息 ID（拒绝临时浮点 ID）、校验 `.bubble.is-out` 本人发送与无附件纯文本指纹、对比时间偏差与归一化原文一字不差、关闭多选/编辑态、仅右键 `.menu-open` 绑定菜单唯一「删除」项、校验单条撤回弹窗（拒绝对话清空或群管删除他人消息弹窗）并自动勾选基础群「为所有人删除」复选框，确认气泡消失；任一环节不一致立即安全跳过，绝不误删。
- 强化**论坛话题防干扰与任务断点续连稳定性**（`web_engine.py`、`core/messager.py`）：
  - **排除置顶消息标题污染**：`_CHAT_VIEW_JS` 严格排除 `.pinned-message`、`.pinned-container` 与 `.reply` 节点并清除私有区字形（`\uE000-\uF8FF`），彻底解决置顶消息轮播导致「话题核对失败」中断问题。
  - **消除话题列表异步竞态与直接路由**：`_enter_topic()` 在 `.topics-container` 初次打开尚未完成行渲染时异步等待加载；`_navigate()` 与 `_open_by_search()` 对论坛群优先直达 `#peer?thread=topic_id` 并识别打开后的 `.topics-slider` 话题抽屉。
  - **消除媒体转圈误超时与增加瞬时重连**：`_LATEST_VIEW_JS` 忽略 `.bubble` 媒体附件内部的加载指示器；批内若发生话题漂移尝试自动恢复重进，发送前阶段（`in_dispatch_zone=False`）遇瞬时导航/同步异常最多自动退避重连 `3` 次而不直接中断，账号冻结、禁言、慢速、Flood 或话题错配仍保持即刻熔断。

## 1.4.3 — 2026-12-02

- 升级**群聊定量发言**为统一分批节奏与可选多时间段调度，并新增日常中文语料生成器：
  - **可选多时间段与统一总配额**：取消原「分批间隔」与「指定时间段」二选一互斥，统一常驻显示计划总条数、每批连续发送条数、句间间隔及批间休息设置；「每日 / 指定时间段定量发送」改为可选项（`windows_enabled`），支持增删最多 `12` 个不重叠时段，每段独立设定发送条数与每日自动触发开关；各时段设定条数合计须包含在总条数之内（`≤ total_count`），时段内部延续使用相同的每批条数与批间休息规则，定时调度同步受当日预设总配额上限约束。
  - **内置 300 条日常语料一键生成**：新增 [static/corpus.js](static/corpus.js) 提供 `300` 条互不重复的 6 汉字以上生活化中文闲聊短句，工作台内容池工具栏新增「生成日常语料」按钮，支持自动替换测试占位符并按需补齐去重。
- 修复实机排查与代码审查发现的多项稳定性缺陷：
  - **修复底部同步误超时**：`_LATEST_VIEW_JS` 排除未读 `@` 提及/表情反应跳底角标，`WebEngine._scroll_chat_bottom()` 在已位于消息底部且无加载器时及时收敛残留跳底状态，避免误报 `无法同步到最新消息`。
  - **清洗群标题私有区图标字形**：在 `_DIALOG_LIST_JS`、`_open_by_search()` 及 `core/config.py` `normalize_config()` 统一剔除 Telegram 私有区字形（`\uE000-\uF8FF`），防止会话标题含残留字符导致搜索匹配失败。
  - **强化多会话按钮定位与调度健壮性**：`WebEngine._click_send_button()` 优先匹配归属目标 peer 的 `.chat.active` 发送按钮；修复 `scheduler_tick()` 遇到单个错过窗口提前退出导致后续到期方案不触发的问题；修复旧版无 `topic_id` 论坛群在群聊发言下拉中的双选中及快捷填入未自动识别话题缺陷。

## 1.4.2 — 2026-12-01

- 完善单群手动签到 / 重签体验与网页引擎斜杠命令派遣可靠性：
  - **单群手动执行免微信推送**：通过工作台发起单群签到或单次重签（单会话 `chats`）时默认跳过 **Server酱** 推送，保留每日推送额度专用于整轮手动与每日定时汇总（仍支持接口显式传参 `notify` 覆盖）。
  - **修复斜杠命令发送前退出浏览器的缺陷**：升级 `WebEngine.send_text()` 在输入完文字后优先点击可见发送按钮（`.btn-send.send`，严格排除麦克风 `.record` 与编辑/定时按钮），并在按键兜底时自动聚焦编辑器及核查新发出气泡，彻底避免 `/checkin` 触发斜杠命令自动补全浮层吞掉 `Enter` 后未发送即报错退出的问题；同步完善空草稿进入但发送前校验中止时的残留文本清理。
- 升级**群聊定量发言（防风控）**节奏引擎与每日签到避让护栏：
  - **分批节奏与高容量池**：移除冗余的「单群单日安全上限」拦截，`total_count` 与候选语料池上限提升至 `300` 条；句间最小间隔红线调整为 `≥ 3` 秒（默认 `5–15` 秒，提供 `3–8 / 5–15 / 10–25 / 30–60 秒` 快捷预设），新增每批连发条数（`1–300`，默认 `10` 条）与批间休息时长（`10–86400` 秒，默认 `300–600` 秒，提供 `1–3 / 5–10 / 10–20 / 30–60 分钟` 快捷预设）；同批次内复用单个浏览器会话并原子保护原会话草稿，批间与让路时自动关闭浏览器并释放执行锁。
  - **每日指定时间段自动发送**：`window` 时间段模式支持勾选「每天在此时间段自动按批定量发送（`daily_enabled`）」，并在界面工作台与 `--schedule` 后台服务中持久化按自然日（含跨零点归属日）去重调度；预设卡片新增一键开启/关闭每日定时控制。
  - **每日签到前后 30 分钟强制间隔保护**：前后双端校验证实群聊时间段与已启用每日定时签到时间的 24 小时环形间距必须 `≥ 30` 分钟（否则在群聊保存/启动及「定时与通知」保存均立即拦截提示），长任务运行进入定时签到前后 `30` 分钟窗口或签到运行期时自动暂停让路至 `waiting_checkin` 并于保护期结束后自动恢复。

## 1.4.1 — 2026-12-01

- 完善**群聊定量发言（防风控）**核心机制与交互体验：
  - 新增**跨任务安全冷却与单群单日配额账本**（持久化于 `data/messager-state.json`）：即使任务手动停止或结束后立即重开，若距上次同账号或同群发送不足 `60` 秒，首条发送前仍强制补齐剩余冷却并叠加随机抖动；支持设置 `daily_limit`（默认 `60`，上限 `200` 条/天），超限或剩余配额不足自动拦截启动，且账号改名/删除同步迁移清理。
  - 新增**阶段性自然休息（`rest_every`）与进群短停顿**：按间隔模式可选每发出 `N` 条后插入可配置的较长随机休息（默认每 `10` 条休息 `180–360` 秒，可按需开启或设为 `0` 关闭）；每轮打开群聊后增加自然停顿再输入发送，节奏更贴近真实人工发言。
  - 新增**群慢速模式（Slow Mode）前置冷却检测**：发送前检测 `.chat-input` 可见慢速倒计时并拦截熔断，同时排除发送后刚启动下一轮倒计时的误报。
  - 新增**暂停 / 继续控制**（`POST /api/messager/pause`、`POST /api/messager/resume`）：支持在不丢失当前进度与语料队列的情况下临时暂停，恢复后按原有剩余安全间隔与时间段容量继续执行（若正在发送当前条则安全恢复草稿后再进入暂停）。
  - 新增**目标会话只读预检**（`POST /api/messager/probe`）与表单效率工具：支持在发言前一键只读检查登录态、论坛话题权限、输入框可用性与风控/慢速限制；为时间段模式接入与「定时与通知」一致的自定义时间选择器；语料池新增实时计数、保序去重清理与 `.txt` 文件导入，常用预设支持新建空白草稿与一键复制。

## 1.4.0 — 2026-12-01

- 新增**群聊定量发言（防风控模式）**工作台模块：支持自定义文案候选池与总量目标（`1–200` 条），提供「按安全间隔」与「指定时间段均匀分布式」双模式，支持顺序循环或非相邻重复的随机洗牌袋，兼容普通群聊与论坛话题。
- 内置多层次防风控与安全护栏：任意两条消息硬性间隔 `≥ 60` 秒（含批内连续发送强制 `60–90` 秒冷却）并叠加随机抖动；窗口剩余不足 `60` 秒自动止损退出；单条原子执行前先备份并恢复原会话草稿；遭遇账号冻结、禁言、慢速模式、Flood 弹窗、临时消息 ID 或草稿恢复异常立即熔断至 `halted_risk`；每日定时/手动签到运行期间自动暂停让路。
- 新增账号冻结与禁言输入框快速识别熔断（`AccountFrozenError` / `ChatRestrictedError`）：当可见会话输入框被冻结或禁言横幅锁定（`contenteditable="false"` 且 `.chat-input-container.is-centering` 可见提示）时，跳过冗余重载与搜索回退并立即中止同账号剩余未发会话，同时严格规避隐藏多语言文案节点误判。
- 修复代码审查发现的多项稳定性问题：按配置与仓库环境变量自动定位本地 Playwright Chromium；补齐全局默认已签到话术 `已完成签到` / `已完成打卡`；裁剪账号名与会话标签空白并清理失效主群标记；同步二轮补查与实发送文本上下文及共用系统兄弟跳过逻辑；优化 `current_user_peer` 冷却缓存、清理已清除聊天与滞留跳底按钮、`Notification` 负数时间差边界、跨轮转日志拼接与多视图输入框焦点保护。

## 1.3.11 — 2026-12-01

- 修复共用签到系统（`share_group`）防重发与同步缺陷：同系统已有已发待核对成员时，工作台待办计数、执行按钮及预览不再将兄弟会话误计为待执行或重复发送；同日新增系统成员在整轮启动前自动补齐共享成功标记。
- 完善只读补查与重判链路：二轮自动补查（`reply_second_pass`）与手动只读补查保留既有草稿恢复告警与原发送上下文，异常时不覆盖原结果；`recheck_eligible` 拒绝含执行错误的硬失败动作，同时工作台详情页为无执行错误的关键词失败项提供「仅补查反馈」入口。
- 改进网页引擎与控制台稳健性：`_CLICK_BUTTON_JS` 优先精准匹配按钮文字并过滤禁用态与外链图标按钮，DOM 重绘脱离句柄时自动重试，`read_button_popup` 支持首读兜底并自动释放弹窗 `MutationObserver`；修复后台扫描取消状态与 409 返回、极速完成任务弹窗竞态、多对一冲突改名校验、删号清理孤立群标题、损坏 CSV 容错及单测与生产日志隔离。

## 1.3.10 — 2026-11-30

- 修复内置默认成功词漏收 `已经签过` 与 `无需重复打卡` 导致含「失败」前缀提示误判为失败的问题，并同步补充 `button_only` 仅按钮模式的只读补查准入、初始按钮快照对比、`rule_mismatch` 提示优先级与详情页/通知文案区分。
- 修复网页引擎通过 `@用户名` 搜索定位后未自动关闭搜索浮层、确认登录有效时未自动补写缺失 `.loggedin` 标记、气泡已移除 `.time` 节点仍误删正文末尾时间文本以及 `load_cfg()` 未捕获读取异常的问题。
- 补齐多步含图动作只读体检中的附件入口与本地图片文件校验，避免单群 `probe` 启动无关账号并支持对无会话账号执行登录态体检；在工作台与 `checkin.py` / `app.py` CLI 补齐批量只读补查（`--recheck`）与只读体检（`--probe`）入口。
- 修复取消扫码登录子进程后状态误记为失败、纯大小写账号改名或孤立 `.loggedin` 冲突校验疏漏、`/api/judge` 沙盒中间确认泛词误报，以及 `/api/logs` 大文件快路径保留残缺首行堆栈的问题。
- 增强 Web 控制台：全局设置新增浏览器内核（`web_browser_channel`）与默认反馈采集范围（`reply_mode`）选择项，完善配置导出时的改名与调度同步、空白/保留账号名预检、会话大小写查重、按钮链接格式预检及动作排序删除边界保护。

## 1.3.9 — 2026-11-29

- 修复网页搜索打开会话后停留在旧历史切片未回到最新消息底部的问题（新增过期切片与未读分隔检测、自动关闭搜索浮层），并过滤消息气泡内的互动表情、角标 Chrome 与零宽字符，限定 `capture.scan` 到当前会话。
- 支持以只读话题模式（`require_composer=False`）执行补查、补查 `command_button` 阶段兼容传入并剥离 `button_mid`，并串行化多账号群组探测时的浏览器启动与登录检测。
- 扩充内置打卡与防重复签到成功关键词，调整配置与文档中默认空闲等待说明与 `mention_self` 说明，并在清空已启用定时任务的账号/群时自动停用调度并给出提示。
- 优化 `/api/stats` 按时间范围跳过历史月份文件并按配置顺序输出统计、`/api/logs` 多行 `Traceback` 按所属日志级别合并过滤，以及控制台关键词空值清理、日志高亮继承、账号运行态实时同步与动作细节展示。

## 1.3.8 — 2026-11-28

- 增强工作台与配置管理体验：支持通过后端解析并校验导入 JSON/YAML 配置与本地导出，新增账号规则搜索、运行日志级别高亮与自动跟随、统计面板按日/账号钻取历史明细、顶部未保存提示跳转与侧栏状态点，以及发送按钮待办计数徽标。
- 修复正式服务器消息 ID 恢复后仍残留陈旧临时 ID 警告的问题：`_execute_group_actions()` 与 `_recheck()` 在补回正式 ID 或完成结果判定后自动收敛告警文案，并在 `/api/status` 中保留 `button_only` 标记、修正进程中断未知发送状态与定时密钥撤销的界面状态同步。
- 增强 Server酱通知与历史补查可靠性：HTTP 代理 `CONNECT` 隧道超时或断连时自动回退直连推送并区分仅含客户端临时 ID 的发送待核对提示；`collect_feedback_history()` 将滚动容器限定在当前激活会话页签，并兼容提取 `a.mention[data-peer-id]` 与 `tg://user?id=` 数字提及。
- 提升前端日志接口与浏览器回归效率：无筛选条件下 `/api/logs` 从文件尾部直接读取最近 500 行避免全量扫描大日志；浏览器 DOM 测试共享单浏览器实例并优先使用 Playwright 内置 Chromium，全量回归耗时大幅缩短。

## 1.3.7 — 2026-11-27

- 修复高未读群打开瞬间因缓存旧切片渲染而提前完成底部同步（`_scroll_chat_bottom`）的问题：检测当前会话在侧栏是否仍带未读数字角标，待跳底按钮就绪或未读角标清除后再落稳，避免从陈旧消息切片发送产生跨数千条的临时消息 ID。
- 修复仅捕获临时消息 ID（含 `.` 后缀）时无法触发正式 ID 恢复的问题：`watch_new_incoming()` 与 `_recheck()` 均在缺少服务器整数 ID 时自动尝试 `recover_sent_mids()` 并合并已恢复的正式 ID，同时完善缺失正式 ID 提示。
- 优化繁忙群 `/api/status` 载荷上限：对非关联（`unrelated`）证据正文做摘要截断并保留最近 12 条，避免群内长篇广告刷屏拖慢工作台轮询。

## 1.3.6 — 2026-11-26

- 修复 Server酱微信推送遇到偶发 TLS 握手超时（`handshake operation timed out`）或握手阶段 EOF 断连时直接失败的问题：在 HTTP 请求发出前安全重试一次（存在本地 HTTP 代理时同步回退直连），且严格不重试已送达或读取阶段异常。
- 优化二轮历史反馈补查（`_recheck`）效率：拉取完整历史窗口后的实时尾随等待上限收敛至 `1.5s`，减少未确认会话二次补查的空等耗时。
- 精简 `evidence` 持久化和 `/api/status` 返回字段，剔除内部按钮列表与冗余运行属性，降低轮询响应体积。
- 将 `tools/fetch_builds.py` 升级为五平台并发流式下载与校验，显著缩短多平台发布拉包耗时。

## 1.3.5 — 2026-11-25

- 修复仅按钮签到（`button_only`）在私聊机器人跨日未点提醒或常驻菜单面板下拒点按钮的问题，支持剥离网页端私有区图标字形与唯一文案匹配，并细化按钮已被收起时的诊断提示。
- 增强按钮点击后的反馈与结果识别：点击前挂载弹窗／Toast 监听以捕获瞬时消失或多条并存的提示，放行含链接文本的单按钮确认弹窗，支持识别纯按钮文案变更，并为 `command_button` 同步接入弹窗与原消息编辑识别。
- 修复高未读繁忙群打开在未读切片位置时 `initial_loading` 阻塞跳转按钮导致 `_scroll_chat_bottom()` 18 秒超时的缺陷，同时将消息区与跳转按钮查询严格限定在当前激活会话页签。
- 补齐默认已签到话术（如「已经签到」「已签过」「签到失败，您今天已经签到过了」）的成功判定，修复 `@` 提及归属（`mention_self`）在结果汇总中来源显示缺失的问题，并在系统 HTTP 代理对 Server酱 TLS 握手异常时自动回退直连推送。

## 1.3.4 — 2026-11-24

- 优化会话定位顺序：非首屏会话优先走毫秒级 `_open_by_search()` 再兜底侧栏滚动，并缩短 `location.hash` 初始等待，显著降低深层会话打开耗时。
- 修复 `_scroll_chat_bottom()` 在 `.chat.is-go-down-visible` 滞留且跳转按钮不可点时白等十余秒的问题，超时 0.4 秒后自动将消息区滚动到底部恢复同步。
- 修复 `command_button` 点击按钮后未刷新反馈计时起点导致等待窗口被前置步骤吃掉的问题，并将已确认结果后的收尾静默等待优化为 `0.8s`。
- Web 工作台 API 启用原生 UTF-8 JSON 输出（关闭 `\uXXXX` 转义），`/api/status`、`/api/history` 与 `/api/logs` 响应体积再降约 26%–30%。

## 1.3.3 — 2026-11-23

- 串行化多账号的浏览器冷启动与登录就绪阶段（登录后各账号仍并发执行签到），并补齐会话列表加载短暂等待与未发送打开超时单次安全重试，消除多账号同时冷启动导致首批会话 45 秒超时的问题。
- 重写 `_open_by_search()` 为单次浏览器端原子元素筛选并补充主名称前缀搜索词（自动切分 `|` / ` - ` / `：` 副标题），搜索定位耗时从秒级降至毫秒级。
- 群聊实时监听补充「唯一提及本账号精确数字 ID（`mention_self`）」可信归属识别，同时严格过滤提及他人的无关回复。

## 1.3.2 — 2026-11-22

- 修复私聊机器人秒删口令时 `command_button` 卡顿 12 秒并跳过点按钮的问题：支持 `aliases` 正式 ID 升级快速放行与私聊新回复送达确认，不再误标仅有临时消息 ID。
- 细化 `button_only` 超时报错诊断，明确区分今日未收到新消息（附最近匹配历史消息时间）、同消息重复按钮、外链/禁用按钮与指定消息缺失。
- 优化 Web 工作台与补查效率：新增品牌 SVG 站点图标消除 `/favicon.ico` 404 报错，精简 `/api/status` 动作摘要降低约 46% 响应体积，后台标签页自动暂停轮询，空话题/自动清屏群补查提前退出；同时将自述文件拆分为独立的 `README.md` 与 `README_EN.md`。

## 1.3.1 — 2026-11-22

- 重构「定时与通知」页的「每天执行时间」与「运行时区」控件：移除浏览器原生时间弹窗，改为支持快捷预设、时分双列选盘与直接输入的自定义时间选择器；修复原 `<datalist>` 在已有值时无法切换其他时区的问题，升级为支持中文城市名/IANA 标识/UTC 偏移检索、本机时区一键填入及 400+ 全量 IANA 时区的下拉选择器。
- 重写中英双语 `README.md`，更新 `docs/assets/automation.png` 匿名截图，并统一 GitHub Release 标题格式（`Telegram Checkin vX.Y.Z`）与无重复表头发布逻辑。

## 1.3.0 — 2026-11-22

- 全新 Telegram Sky 浅色与夜色主题，重构界面样式令牌与对比度（达标 WCAG AA），修复桌面端操作列按钮裁切、暗色切屏闪烁、中文输入法搜索中断及弹窗遮挡提示等问题，并更新文档匿名截图。
- 改进仅按钮签到：同一等待窗口联合监测机器人结果弹窗、非模态提示、原按钮消息更新与新回复，支持只读频道或无输入框会话，兼容公开群链接与带参数的 Telegram 消息链接。
- 增强执行与防重发稳定性：修复输入超时状态标记、共用系统二次运行与补查传播、论坛非首屏话题滚动定位、本机与服务器时钟微差容错、草稿恢复与多行图片说明换行，以及 `command_button` 表情按钮匹配。
- 改进后端可靠性与安全性：Windows 文件锁改为立即非阻塞、原子写入增加瞬时占用退避重试、Server酱推送支持脱敏错误分类与纯 SOCKS 代理直连回退；修复账号删除与互换改名时的定时配置联动、损坏密钥文件可重写修复、隐藏 API 中的访问令牌并补充安全响应头。

## 1.2.11 — 2026-11-19

- 新增仅按钮签到，直接点击机器人消息中的指定按钮，读取结果弹窗并写入执行记录。
- 添加会话时直接标明机器人私聊无话题，刷新论坛群会显示话题数或失败原因。

## 1.2.10 — 2026-11-19

- 修复 Telegram 会话列表加载期间被误判为空并写入缓存的问题；读取失败时可刷新重试。
- 账号卡片整块可切换，添加会话弹窗的关闭和返回入口改为带图标的按钮。
- 执行记录按日期分组，按筛选条件汇总状态，点击记录可展开完整反馈。

## 1.2.9 — 2026-11-17

- 只读补查回看原发送时间的历史消息；缺少消息 ID 时，依据唯一自发消息或明确提及当前账号 ID 的关联回复恢复证据，保持禁止重复发送。
- 修复回复关联信息晚于正文出现时漏识别的问题，消息正文不再混入表情回应、头像缩写和发送状态时间。
- 重写 README，明确五平台启动、使用流程、结果含义与数据目录。

## 1.2.8 — 2026-11-17

- 发布隐私检查覆盖提交作者、提交者、标签元数据及所有分支和标签，避免只扫描提交说明时漏检账号标识。
- 界面回归等待对应请求完成后再核对提交内容，避免不同平台的异步时序造成误报。

## 1.2.7 — 2026-11-16

- 新任务入队时清除上一轮的临时进度，避免启动瞬间显示旧会话或“已完成”；忙碌时拒绝的新请求保留当前任务进度。

## 1.2.6 — 2026-11-14

- 导航回退结束后复核目标会话与发送框，避免界面刚完成加载时误报打开失败；保留目标 ID 核验。
- 目标已打开但发送框不可用时显示具体原因，提示只读检查；失败证据记录本次实际会话 ID，避免沿用上一会话。
- CI 可将已验证的平台包暂存到指定发行草稿，避免临时构建存储配额阻断发版；仍须完整附件校验后由发布工具正式发布。

## 1.2.5 — 2026-11-12

- 待确认会话区分判定词未命中、按钮未完成和缺少消息 ID；规则失配可直接打开对应编辑器，保留原有判定要求。
- 修复账号有未保存改名时，从会话详情进入规则编辑可能定位失败的问题，保留配置草稿。
- 附件改为分块并行上传，正式发布前校验远端文件及允许清单；上传失败或附件异常时保留草稿和本地包。

## 1.2.4 — 2026-11-11

- 继续签到的确认提示不再因背景文案中的泛失败词误判，保留明确结果和自定义关键词优先级。
- 收到处理中或待确认提示后，继续在配置时限内观察最终反馈；已确认的结果仍可提前结束等待。
- 只读补查可以重新核对有发送证据的关键词误判，保留未完成按钮等执行错误和原始记录。
- 单独记录必需按钮是否全部完成，发送回执不确定时不能仅凭后续文字将未执行的按钮步骤判为成功。

## 1.2.3 — 2026-11-09

- 换群优先点击精确会话 ID 的列表项，减少回退和旧会话检查；合并完成标记和结果保存，准备消息的耗时抵扣发送间隔。
- 适配新版图片预览发送控件，按界面状态等待准备和发送完成，移除固定等待。
- 图片步骤失败或取消后关闭本轮预览再恢复草稿；已有用户预览保持原样，发送状态不明时保留核对保护。

## 1.2.2 — 2026-11-08

- 发送前同步到最新消息，使用真实点击处理向下箭头和消息区加载；反馈计时从实际发送后开始。
- 完成一个会话后立即打开下一个，导航和反馈耗时抵扣发送间隔。
- 工作台显示发送后计时，可一键定位当前会话；无桌面服务器自动使用后台浏览器。
- 发送前保存待核对状态，进程中断后避免盲目重发；独立包补齐 Linux 服务模板并加入服务重启回归。

## 1.2.1 — 2026-11-07

- 精简发行说明与公开文档，移除内部维护和发布约定。
- 上传并校验发行附件后自动删除本地包，避免安装包堆积。

## 1.2.0 — 2026-11-07

- 提供 Windows x64、Linux x64/ARM64、macOS Intel/Apple 芯片独立发行构建，免装 Python；浏览器由首次安装命令下载。
- 统一 GUI、扫码、单次执行、定时、浏览器安装和本机诊断入口；修复打包后扫码子进程和网页资源定位问题。
- 修复 Windows 时间精度差异导致新话题缓存失效的问题，稳定跨平台浏览器回归的观察窗口。
- 区分程序资源与持久数据，支持 `CHECKIN_HOME` / `--home`；替换程序包不覆盖登录和签到状态。
- 加入五平台构建、浏览器启动和匿名 GUI 回归，发布包核对源提交、平台、版本及完整性。
- 增加源码与可达历史隐私检查、公开图片审核清单；公开测试示例匿名化。
- 移除废弃导航及报告发送代码，清理工具只保留当前版本各平台包，并清理已识别的构建缓存与一次性审计脚本。
- 重写 README、发行说明和部署文档，说明下载包区别、SHA-256 用途、Server酱设置入口与云端验收边界。

## 1.1.0 — 2026-11-06

- 重新设计工作台：浅色侧栏与青绿色主色、紧凑概览、账号范围工具栏、可折叠分类与条件标签，列表将结果和操作分栏；手机使用底部导航和会话卡片。
- 添加会话时自动识别论坛群，读取话题列表并选择发送位置；同时保存话题名称与 ID，同名话题按 ID 区分。更换群时清除旧话题，普通会话批量添加不再继承旧话题。
- 搜索支持话题、系统和签到方式；修复“查看待处理”残留分类而隐藏异常，主签到按钮跟随当前账号范围。
- 修复“回到最新消息”按钮消失引起的点击超时；导航对短暂断网有限重试，发送前继续严格核验目标。
- 等待临时发送 ID 转为服务器 ID，减少慢网络下成功反馈漏关联；证据不足仍保留待核对，不自动重发。
- 多步签到在后续准备失败或取消时保留之前的发送证据与当天标记，避免整轮再次发送。
- 更新文档、匿名界面截图和话题选择回归，部署方式与依赖不变。

## 1.0.3 — 2026-11-05

- 工作台改用石墨色导航、统一中文字体、状态卡片和清晰的结果标签，完善浅色、深色与窄屏布局。
- 增加会话类型、签到方式、动作结构和共用系统组合筛选；多步动作可按其中任一签到方式找到，不再仅显示第一步。
- 统计卡片可直接筛选，按所选账号统计；异常优先会实际调整列表顺序，分类重置保留账号范围。
- 手机会话行补回账号标识，平板支持详情跳转与返回；筛选保留键盘焦点，空列表可一键清除条件。
- 更新匿名截图，修正深色切换时按钮背景延迟引起的短暂对比度问题。

## 1.0.2 — 2026-11-04

- 重写 GitHub README，按安装、首次使用、手动操作、自定义定时、微信推送和数据升级组织内容。
- 增加匿名工作台与定时通知截图，将详细判定、配置和开发说明移入独立文档。
- 发布包包含已审查的 README 图片，离线查看文档时也能显示界面预览。

## 1.0.1 — 2026-11-04

- 微信推送改为“结果总览 → 账号概览 → 分类明细”，草稿异常、失败与待核对项优先，成功项集中列在最后。
- 待处理项显示简短原因，区分发送状态不明、未发送失败、发送后失败和候选反馈未关联；论坛会话显示话题，共享成功注明来源。
- 微信卡片带统计摘要；取消、中断及草稿异常有独立提醒，长列表按完整行截断并提示省略。
- 测试通知使用保存的计划账号范围与当日结果，直接预览新样式，全程不触发签到。

## 1.0.0 — 2026-11-04

- 工作台重构，支持单账号、单群签到、执行预览、实时进度、只读体检与反馈补查。
- 更严格的会话/话题核验，精确话题 ID 缓存与反馈归属，发送后保留证据，防止不确定状态下重复发送。
- 原草稿先备份清空，签到后恢复；失败和取消同样恢复，恢复异常保留备份。
- 每日定时签到，支持时区、账号范围、服务恢复补跑、重启持久化与跨进程互斥。
- Server酱微信摘要通知、测试通知与异常模式；密钥单独保存，通知失败不影响签到。
- 签到日期统一使用配置时区，控制台采用 Waitress，提供 Linux systemd 部署示例。
- 论坛发送后消息区重建时，最多条件等待 8 秒登记消息 ID；不补发原消息。
- 修复补查 JSON 序列化、任务范围校验、历史描述、状态原子保存和取消后的清理。
- 提供保守清理、密钥扫描、源码打包、清单/校验及 GitHub Release 发布流程。
