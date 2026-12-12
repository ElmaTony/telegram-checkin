<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin icon">

  <h1>Telegram Checkin</h1>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong>
  </p>

  <p><strong>End-to-End Multi-Account Telegram Web Automation Workbench</strong></p>
  <p>No <code>api_id</code> or <code>api_hash</code> required · Built for desktop and 24/7 unattended low-spec Windows &amp; Linux cloud servers</p>

  <p>
    <a href="#installation--quick-start"><strong>Download v1.7.1</strong></a> ·
    <a href="#core-capabilities">Capabilities</a> ·
    <a href="#unattended-cloud-pipeline">Cloud Pipeline</a> ·
    <a href="#screenshots">Screenshots</a> ·
    <a href="#cloud-deployment--zero-rescan-migration">Cloud Deploy</a> ·
    <a href="#cli-reference">CLI Reference</a> ·
    <a href="CHANGELOG.md">Changelog</a>
  </p>

  <p>
    <a href="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml"><img src="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml/badge.svg" alt="Build"></a>
    <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab" alt="Python 3.11+">
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-4a607a" alt="Windows | macOS | Linux">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-137347" alt="MIT License"></a>
  </p>

  <br>

  <img src="docs/assets/workbench.png" width="880" alt="Telegram Checkin workbench interface">

  <p><sub>All screenshots use anonymous fixture data · Built-in Graphite light &amp; night themes</sub></p>
</div>

---

## Core Capabilities

| Module | Key Design |
| --- | --- |
| **Zero API Credentials & Full Chat Coverage** | Drives Telegram Web K via Playwright with one-time QR login; supports standard groups, read-only channels, private bots, and **Forum Topics** with automatic topic discovery; supports **per-account & per-chat enable toggles, per-account `web_proxy`, per-chat wait overrides, and cross-account multi-select batch check-in / read-only recheck**. |
| **Six Action Types & Shared Systems** | Supports text, slash commands, button-only, command + multi-step inline buttons, image + caption, image-only, and sequential multi-action chains; includes random message lines, `{n}` / `X` numeric wildcards, and **shared check-in systems** (primary-first execution with automatic group-wide completion). |
| **Evidence Attribution & Anti-Resend** | Anchors every action to message IDs and send-time boundaries across bot replies, modal popups, toasts, and button edits (preserving ephemeral bubbles and auto-deleted command evidence) to separate **Success / Unconfirmed / Failed**; sent or uncertain chats default to read-only rechecks instead of blind resends. |
| **Lossless Cloud Draft Protection** | Automatically backs up and cuts existing composer drafts before acting, then restores them to the exact account, chat, and forum topic upon success, failure, or cancellation; preserves a local backup with an explicit warning if safe restoration cannot be verified. |
| **6-Stage Unattended Cloud Pipeline** | Timezone-independent daily scheduler orchestrating **cooperative Messager lock-yield → main check-in round → safe cooldown retry strictly for 0-sent transient timeouts → delayed read-only recheck → WeChat (ServerChan) summary push → automatic Messager resume & linked dispatch**, backed by self-healing scheduler lock takeover. |
| **Parallel Anti-Flood Group Messager** | True per-account parallel messaging with decoupled whole-scheme reservations (`once` / `daily` / `weekly` weekdays, plus an optional **daily cutoff stop time** that halts cleanly without compressing intervals while still finishing scheduled auto-deletes), timed sub-window minimum count guarantees (`min_count`), punctual check-in linking, paragraph splitting & cross-run deduplication (zero built-in sentences in public source), official rate-limit circuit breakers, and multi-lock verified delayed auto-deletion. |
| **Low-Spec Cloud Optimization & Safe Auto-Update** | Built-in **Low-Resource Browser Mode** for 1–2 GB Windows/Linux cloud VMs (disables hardware GPU cleanly without crashing headless rendering, blocks auto-playing media/sticker decoding, prevents Windows RDP occlusion throttling, and caps renderer processes and caches) plus zero-I/O mtime-cached polling; performs **pre-launch Telegram proxy/VPN connectivity preflight** before every browser task (combining OS trust store + bundled `certifi` CAs with automatic read-only two-stage verification for TLS cert-chain mismatches, supporting multi-user Windows registry/PAC/WinHTTP proxies, dual-stack TUN, local port scanning, an optional `skip_proxy_preflight` global toggle, and one-click Telegram & GitHub proxy testing) with unified single-kernel resolution across headed and headless runs; proxy-first update acceleration (HTTP/HTTPS/SOCKS5) with live speed/ETA, `.sha256` & manifest verification, stale ETag 304 self-healing, and a hardened detached Windows swapper with leftover-process cleanup and automatic rollback. |

---

## Unattended Cloud Pipeline

Once the daily schedule is enabled, the daemon executes a closed-loop 6-stage workflow designed for maximum resilience without ever double-sending:

```mermaid
flowchart LR
    A["1. Punctual Trigger + Yield"] --> B["2. Bounded Parallel Check-in"]
    B --> C["3. 0-Sent Transient Retry"]
    C --> D["4. Delayed Read-Only Recheck"]
    D --> E["5. WeChat Summary Push"]
    E --> F["6. Resume + Linked Dispatch"]
```

- **Strict Anti-Resend Invariant**: Automatic failure retry (`auto_retry_failed`) is restricted exclusively to chats with `0` dispatches and `0` button clicks that hit recoverable network/load timeouts (excluding frozen accounts, restricted chats, logged-out sessions, or config errors). Any chat that already dispatched or has an uncertain delivery state only enters read-only recheck (`auto_recheck`).
- **One-Click Low-Spec Cloud Preset**: Click **Apply Low-Spec Cloud Preset (`一键套用低配云端推荐配置`)** under **Schedule & Notifications** to configure headless execution, low-resource browser flags, single-browser concurrency capping, and full pipeline fault tolerance in one click.

---

## Screenshots

### Schedule & Cloud Pipeline Configuration
<img src="docs/assets/automation.png" width="880" alt="Schedule and cloud pipeline configuration view">

<details>
<summary>Expand: Forum Topic Picker Dialog</summary>

<br>

<img src="docs/assets/topic-picker.png" width="880" alt="Forum topic picker dialog">

</details>

---

## Installation & Quick Start

### Option 1: Standalone Packages (Recommended, No Python Required)

Download the archive for your OS from **[Latest Release](https://github.com/ElmaTony/telegram-checkin/releases/latest)** and keep the extracted folder structure intact (verify against the matching `.sha256` checksum):

| OS & Architecture | Release Archive |
| --- | --- |
| Windows x64 | `telegram-checkin-v*-windows-x64.zip` |
| Linux x64 | `telegram-checkin-v*-linux-x64.tar.gz` |
| Linux ARM64 | `telegram-checkin-v*-linux-arm64.tar.gz` |
| macOS Apple Silicon | `telegram-checkin-v*-macos-arm64.tar.gz` |
| macOS Intel | `telegram-checkin-v*-macos-x64.tar.gz` |

Install the Chromium kernel once, then launch the workbench:

```powershell
# Windows (PowerShell) — single-kernel install (avoids duplicate headless_shell download)
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

```bash
# macOS / Linux (add --only-shell on headless Linux servers to save ~200 MB)
./telegram-checkin --install-browser
./telegram-checkin
```

Open **[http://127.0.0.1:8577](http://127.0.0.1:8577)** in your browser.

> [!NOTE]
> Network connectivity to Telegram Web is required. On Linux, run `sudo ./telegram-checkin --install-browser-deps` if system browser libraries are missing. macOS archives are currently unsigned/unnotarized and require allowing first launch in System Settings.

### Option 2: Run from Source (Python 3.11+)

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

### Four Steps to Go Live

1. **Add & Sign In Accounts**: Add an account under **Accounts & Rules (`账号与规则`)** and save; sign in via a local browser window, **headless Web UI remote QR + 2FA password login**, or by importing a cloud migration bundle without re-scanning.
2. **Select Chats & Rules**: Pick groups, channels, or bots directly from your Telegram dialog list (forum groups automatically list topics), then configure check-in actions and optional custom keywords.
3. **Run & Verify Evidence**: Execute all pending chats, a single account, or **multi-selected chats** for batch check-in / read-only recheck on the **Workbench (`签到工作台`)**, and inspect attributed replies and message IDs.
4. **Enable Unattended Schedule**: Turn on the daily schedule under **Schedule & Notifications (`定时与通知`)**, optionally apply the **Low-Spec Cloud Preset**, save your ServerChan `SendKey`, and send a test push.

---

## Cloud Deployment & Zero-Rescan Migration

Migrate signed-in Telegram sessions from your desktop to a **Windows Cloud Server** or **Linux VPS** completely offline without re-scanning QR codes while preserving same-day anti-resend ledgers (local private corpora in `data/local-corpus.json` are never exported):

### 1. Export a Slimmed Bundle Locally

```powershell
# Export an ultra-compact bundle containing only offline auth sessions & check-in rules (excludes corpus & CSV history)
.\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history

# Or build an all-in-one lock-free Windows Cloud-Ready deployment zip (app + sessions + auto-adapt & autostart scripts)
.\telegram-checkin.exe --pack-cloud-ready TelegramCheckin-Cloud-Ready.zip --app-dir .\ --no-messager
```

### 2. Windows Cloud Server (Optimized for 1–2 GB RAM VMs)

- **Cloud-Ready Zip**: Extract to an ASCII path (e.g. `C:\TelegramCheckin`) and run `Start-GUI.bat` — automatically clears dead loopback proxies to restore system/port auto-detection, caps concurrency for low RAM, enables low-resource Chromium mode, disables Windows CMD `QuickEdit` click-freezes, installs single-kernel Chromium only when missing, and enforces single-instance lock protection. Use `Run-Headless-Service.bat` for silent headless hosting, and run `Install-AutoStart-Task.bat` as Administrator to register unattended boot autostart (runs 30s after boot without requiring RDP logon, with no 72-hour execution timeout and automatic restart on failure; pass `/logon` for interactive logon trigger).
- **Standalone Package**: Extract `windows-x64.zip`, then upload `cloud-bundle.zip` directly from the Web UI (**Import Cloud Migration Bundle**) or run `.\telegram-checkin.exe --import-data cloud-bundle.zip`.

### 3. Linux Cloud Server One-Command Setup (Ubuntu 22.04 / 24.04)

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
# Installs headless-shell Chromium, imports & adapts the bundle, runs full diagnostics, and registers systemd (use --swap 2048 on 1-2G VMs)
sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
```

Access the remote console securely over an SSH tunnel: `ssh -L 8577:127.0.0.1:8577 user@server` (binding to non-loopback addresses strictly requires `CHECKIN_GUI_TOKEN`). See **[docs/CLOUD.md](docs/CLOUD.md)** (Chinese) for full operational details.

---

## CLI Reference

| Flag | Description |
| --- | --- |
| *(none)* / `--gui` | Start the Web Workbench and built-in scheduler (`http://127.0.0.1:8577` by default) |
| `--schedule` | Run the unattended scheduler daemon in pure headless CLI mode (mutually exclusive with `--gui`) |
| `--run` | Execute one check-in round and exit (combine with `--account <name>` for a single account) |
| `--recheck` | Read-only feedback recheck for today's unconfirmed chats without resending (`--account <name>` supported) |
| `--probe` | Read-only health check for account sign-in status, target chats, and forum topics (sends nothing) |
| `--status` | Instant offline JSON snapshot of version, login markers, staged sessions, today's counts, schedule, and Messager |
| `--doctor --browser --network` | Diagnose web assets, data permissions, timezone DB, headless Chromium launch, and Telegram Web latency |
| `--install-browser` | Download Chromium (`--only-shell` recommended on headless servers; `--no-shell` for single-kernel desktop) |
| `--export-data <path>` | Export a SHA-256 deduplicated offline migration bundle (`.zip`; supports `--no-messager` & `--no-history`) |
| `--import-data <path>` | Verify manifest hashes and import a migration bundle with automatic host & low-RAM adaptation |
| `--inspect-bundle <path>` | Verify migration bundle integrity read-only and print an account/session summary |
| `--adapt-cloud` | Idempotently adapt dead loopback proxies, unavailable browser channels, low-resource mode, and concurrency caps |
| `--pack-cloud-ready <path>` | Build a clean, lock-free standalone Cloud-Ready deployment zip (add `--with-browser` for offline kernel embedding) |
| `--check-update` / `--update` | Check GitHub Releases, download proxy-first with `.sha256` & manifest verification, and apply delta or lock-free updates |
| `--notify-test` | Send a ServerChan WeChat preview notification using saved state without triggering check-ins |
| `--home <dir>` | Override the persistent data directory (equivalent to `CHECKIN_HOME`) |

---

## Safety Invariants & Data Storage

- **Tri-State Verdicts & Anti-Resend**: **Success** requires verified feedback attributed to the account (or shared-system propagation); **Unconfirmed** means a send occurred without conclusive attribution — always run **Read-Only Recheck** before resending; **Failed** separates pre-send failures from post-send failures.
- **Official Rate-Limit Guardrails**: Group messaging enforces `≥ 3`-second intervals and `≥ 30`-minute separation from daily check-ins; group slow-mode waits out cooldowns automatically, while frozen accounts, chat bans, or official Telegram flood limits (`FROZEN`, `PEER_FLOOD`, long/repeated `FLOOD_WAIT`) trigger an immediate circuit-breaker halt and alert.
- **Isolated Persistent Data**: Source installs default to the repository root, while standalone packages store user data in OS user directories (overridable via `--home` or `CHECKIN_HOME`) and are never overwritten during in-place updates:
  - **Windows**: `%LOCALAPPDATA%\TelegramCheckin`
  - **Linux**: `~/.local/share/telegram-checkin` (respects `XDG_DATA_HOME`)
  - **macOS**: `~/Library/Application Support/TelegramCheckin`

> [!IMPORTANT]
> Your data directory and exported migration bundles contain `config.yaml`, live Telegram browser sessions, `data/secrets.json` (SendKey), and check-in ledgers. Keep them strictly private, never commit or upload them publicly, and never run active schedules for the same account on multiple hosts simultaneously.

---

## Documentation

**[Configuration & Verdict Reference](docs/CONFIGURATION.md)** (Chinese) · **[Cloud Deployment Guide](docs/CLOUD.md)** (Chinese) · **[Changelog](CHANGELOG.md)** (Chinese) · **[MIT License](LICENSE)**
