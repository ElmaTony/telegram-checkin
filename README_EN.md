<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin icon">

  <h1>Telegram Checkin</h1>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong>
  </p>

  <p><strong>Multi-account Telegram Web automation workbench for check-ins and scheduled group messaging</strong></p>
  <p>No <code>api_id</code> or <code>api_hash</code> required. Sign in once via QR code and run 24/7 unattended across desktop, mobile <code>/m</code> remote control, and low-spec Windows &amp; Linux cloud servers.</p>

  <p>
    <a href="#download--verification"><strong>Download v1.16.0</strong></a> ·
    <a href="#architecture-overview">Architecture</a> ·
    <a href="#feature-reference">Features</a> ·
    <a href="#screenshots">Screenshots</a> ·
    <a href="#installation--quick-start">Quick Start</a> ·
    <a href="#cloud-deployment--offline-migration">Cloud Deploy</a> ·
    <a href="#security-authorization--data-isolation">Security &amp; Data</a> ·
    <a href="#cli-reference">CLI Reference</a> ·
    <a href="#faq">FAQ</a> ·
    <a href="CHANGELOG.md">Changelog</a>
  </p>

  <p>
    <a href="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml"><img src="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml/badge.svg" alt="Build"></a>
    <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab" alt="Python 3.11+">
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-4a607a" alt="Windows | macOS | Linux">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-CC%20BY--NC%204.0-137347" alt="CC BY-NC 4.0 License"></a>
  </p>

  <br>

  <img src="docs/assets/workbench.png" width="880" alt="Telegram Checkin workbench interface">

  <p><sub>All screenshots use anonymous fixture data · Built-in Apple Liquid Glass light &amp; night themes</sub></p>
</div>

---

## Architecture Overview

Telegram Checkin drives isolated Chromium profiles against **Telegram Web K (`web.telegram.org/k/`)** via Playwright—eliminating the need for Telegram API credentials while providing a deterministic local control plane for anti-resend ledgers, lossless draft preservation, and unattended scheduling.

| Layer | Responsibilities & Design |
| --- | --- |
| **Dual-UI Control Plane (`/` & `/m`)** | Desktop workbench (`/`) and mobile remote console (`/m`) share a unified four-tier Apple Liquid Glass optical material system (Daylight / Midnight / System), offline SVG QR onboarding, headless Web QR + 2FA login, live logs, and inline paused parameter editing. |
| **Scheduling & Orchestration** | Custom IANA timezone daily check-ins, bounded multi-account concurrency (`messager_max_concurrency`), ServerChan WeChat summaries, verified atomic self-updates, and cooperative lock yielding between check-ins and group messaging. |
| **Web K Engine & Attribution** | Verifies visible chat title, numeric peer ID, and exact forum `topic_id` before every action; attributes bot replies via message ID + timestamp boundaries using a non-destructive `MutationObserver`, with pre-send typing verification, short slow-mode cooldown recovery, unsent browser-crash self-healing, and lossless cloud draft restoration. |
| **Security & Data Isolation** | OS-level non-blocking file locks, atomic file replacement, OS-isolated standalone data directories, mandatory token auth on non-loopback bindings, and an Ed25519 offline token + async signed revocation gate scoped exclusively to group messaging. |

```mermaid
flowchart LR
    A["1. Punctual Trigger + Yield"] --> B["2. Bounded Parallel Check-in"]
    B --> C["3. Retry Unsent Failures"]
    C --> D["4. Delayed Read-Only Recheck"]
    D --> E["5. WeChat Summary Push"]
    E --> F["6. Resume + Linked Dispatch"]
```

---

## Feature Reference

### 1. API-Free Multi-Account & Full Chat Coverage

- **Persistent One-Time QR Sign-In**: Each account runs in an isolated Chromium profile directory. Supports desktop QR windows, headless Web UI remote QR + Cloud Password (2FA) sign-in, and offline cross-platform session migration.
- **Every Telegram Conversation Type**: Supports standard groups, read-only channels, private bots, and **Forum Topics** with automatic topic discovery and dual verification on full title + exact `topic_id`.
- **Granular Controls**: Per-account and per-chat enable toggles (`enabled`), account ordering, per-chat reply-wait overrides (`reply_wait_seconds`), cross-account rule copying, per-account proxies (`web_proxy`), and validated config import/export.

### 2. Six Action Modes, Multi-Step Chains & Shared Systems

Combine one or multiple sequential actions per chat—each evaluated independently against its own send boundary:

| Action Mode | Use Case & Capabilities |
| --- | --- |
| **Text** | Sends plain text; multiple lines pick one randomly per run. |
| **Command** | Dispatches slash commands (e.g., `/checkin`) while guarding against autocomplete swallowing Enter. |
| **Command + Button** | Sends a command then clicks multi-step inline buttons in order, tracking popups, toasts, and button edits. |
| **Button Only** | Clicks an existing inline button directly (works in read-only announcement channels or muted chats); private chats auto-pick the latest matching button. |
| **Image + Caption** | Uploads a single image or randomly selected local images with caption, with authenticated preview and cross-platform path normalization. |
| **Image Only** | Uploads images without text; migration exports automatically deduplicate referenced images by SHA-256. |

- **Shared Check-In Systems (`share_group`)**: Group chats backed by the same check-in service under one system name with an optional primary chat; once any member confirms success, the rest are marked shared-complete without resending.
- **Custom Keywords & Offline Sandbox**: Supports global and per-chat success/fail phrases with numeric wildcards (`X` / `{n}`), plus an offline keyword sandbox to test real bot responses without touching Telegram.

### 3. Verifiable Attribution, Anti-Resend & Read-Only Rechecks

Every verdict is anchored to **server message IDs and send timestamps** so unrelated messages from other group members never produce false positives:

| Verdict | Meaning | Recommended Handling & Anti-Resend Policy |
| --- | --- | --- |
| **Confirmed** | Verified reply linked to your message, exclusive self-UID mention, private bot reply, or shared-system completion. | Automatically skipped in routine and pending runs to prevent duplicate sends. |
| **Unconfirmed** | Message was dispatched or button clicked, but no attributed result has been confirmed yet. | **Run Read-Only Recheck first** (scans historical context without resending); supports batch UI recheck and CLI `--recheck`. |
| **Failed** | Navigation, permission, mute, account freeze, or missing-button error. | Distinguishes pre-send failures (`sent=false`, eligible for safe retry) from post-send failures (prompts manual verification before resending). |

### 4. Lossless Cloud Draft Protection

Before acting in any chat, the engine backs up the existing draft (including multiline text and Emoji restoration) under `checkin-drafts/` and clears the composer. Upon completion—whether succeeded, failed, or cancelled—the original draft is restored to the exact account, chat, and forum topic so Telegram syncs it back to the cloud. If the chat state changed or safe restoration cannot be verified, the local backup is preserved with a clear warning.

### 5. Unattended Scheduling, Notifications & Parallel Group Messaging

- **6-Stage Unattended Pipeline**: Custom IANA timezone daily scheduling with catch-up (`catch_up`), cooperative messager yielding, strict unsent-only transient failure retries, delayed read-only rechecks, ServerChan WeChat summaries (with `only_on_issues`), and automatic messager resume/linked dispatch.
- **Parallel Multi-Account Group Messaging**:
  - **Pacing & Sliding-Window Cap**: Configurable total count, batch size, per-message intervals (`≥ 3s`), inter-batch rest, and persistent **scheme-level `max_per_minute` (`1–60` msgs / 60s)** enforced across pauses, restarts, and resumes.
  - **Flexible Reservations & Cutoffs**: Whole-scheme reservations (`once`, `daily`, or `weekly` weekday selections with optional random start jitter), multi-window sub-tasks with minimum-count checks (`min_count`), and scheme-level **`stop_time`** cutoffs (including overnight cutoffs) enforced uniformly across manual, scheduled, and resumed runs.
  - **Large Corpora, Inline Paused Edits & Self-Healing**: Manage and hot-swap multi-file `.txt` corpora (up to 100,000 lines per file; 50,000-line manual pool; zero built-in sentences in public source); edit remaining count, pacing, rate cap, cutoff time, auto-delete (`5–86400s` verified self-message deletion), and active corpus while paused; handles slow mode automatically, halts safely on `FROZEN`/`PEER_FLOOD`/long flood waits, and retries transient interruptions with exponential backoff.

### 6. Unified Apple Liquid Glass UI & Mobile Remote (`/m`)

- **Shared Optical Material System**: Desktop `/` and mobile `/m` share the Apple Liquid Glass 2.0 four-tier spatial hierarchy and light/dark/system glass tokens, featuring color-accurate RGB refraction lenses (lossless `feComposite` channel synthesis), background-composited specular highlights, tactile horizontal drag-to-switch fluid lenses (mobile TabBar, segmented controls, theme switcher, and desktop filter bar), spring micro-physics, and running-state Merge shimmer bands—with full `prefers-reduced-motion` and no-blur fallbacks.
- **Zero-Install Mobile Remote (`/m`)**: Desktop topbar includes an offline SVG QR modal with TUN-filtered LAN IP detection, one-click `0.0.0.0` binding + auto-generated `gui_token` (with deferred saving while tasks run), direct cloud public-IP probing (`gui_public_url`), and `#token=` onboarding. `/m` supports overview monitoring, resend-guarded confirmations, remote QR + 2FA login, live multi-slot messaging adjustments, and system diagnostics.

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

## Download & Verification

Current stable release: **v1.16.0**. Standalone packages bundle the complete Python runtime—no separate Python installation is needed; only Chromium is installed on first setup.

| Platform & Architecture | Standalone Archive | SHA-256 |
| --- | --- | --- |
| **Windows x64** | [`telegram-checkin-v1.16.0-windows-x64.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-windows-x64.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-windows-x64.zip.sha256) |
| **Linux x64** | [`telegram-checkin-v1.16.0-linux-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-x64.tar.gz.sha256) |
| **Linux ARM64** | [`telegram-checkin-v1.16.0-linux-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-linux-arm64.tar.gz.sha256) |
| **macOS Apple Silicon** | [`telegram-checkin-v1.16.0-macos-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-arm64.tar.gz.sha256) |
| **macOS Intel** | [`telegram-checkin-v1.16.0-macos-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0-macos-x64.tar.gz.sha256) |

[Download v1.16.0 Release Source Archive](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0.zip) ([`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.16.0/telegram-checkin-v1.16.0.zip.sha256)) · [Latest Release](https://github.com/ElmaTony/telegram-checkin/releases/latest) · [All Releases](https://github.com/ElmaTony/telegram-checkin/releases)

<details>
<summary>Verify SHA-256 checksums</summary>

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
> Network or proxy access to Telegram Web is required. On Linux, run `sudo ./telegram-checkin --install-browser-deps` if Chromium system libraries are missing. macOS standalone builds are currently unnotarized and must be allowed in **System Settings → Privacy & Security** on first launch.

---

## Installation & Quick Start

### 1. Install Chromium and Launch

Extract the archive while keeping its directory structure intact, install the browser kernel once, and start the workbench:

```powershell
# Windows (PowerShell) — single-kernel install (skips redundant headless shell)
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

```bash
# macOS / Linux (add --only-shell on headless Linux servers to save disk space)
./telegram-checkin --install-browser
./telegram-checkin
```

Open **[http://127.0.0.1:8577](http://127.0.0.1:8577)** in your browser, or access **`/m`** from your phone (or scan via the desktop topbar Mobile Remote button).

<details>
<summary>Run from source (Python 3.11+)</summary>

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

### 2. Four Steps to Go Live

1. **Add & Sign In Accounts**: Add an account under **Accounts & Rules (`账号与规则`)** and save; authenticate via local QR window, headless Web UI QR + 2FA, or an imported offline migration bundle.
2. **Select Chats & Rules**: Pick target groups, channels, or bots from your dialog list (forum groups list topics automatically), then define action chains, shared systems, and optional custom keywords.
3. **Run & Inspect Evidence**: Run all pending chats, a single account, or multi-selected batch check-ins / read-only rechecks from the **Workbench (`签到工作台`)**, and verify replies, message IDs, and draft status in the inspector.
4. **Enable Daily Automation**: Set your daily trigger time and IANA timezone under **Schedule & Notifications (`定时与通知`)** (or apply the one-click **Low-Spec Cloud Preset**), add your ServerChan `SendKey`, and verify with a test push.

---

## Cloud Deployment & Offline Migration

Migrate signed-in multi-account sessions from desktop to **Windows** or **Linux** cloud servers (tuned for 1–2 GB RAM VMs) completely offline without re-scanning QR codes while preserving same-day anti-resend records.

### 1. Export a Slimmed Bundle Locally

```powershell
# Export only offline sessions, check-in rules, and keys (excludes corpus & CSV history; typically tens of KB)
.\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history

# Read-only integrity & account summary inspection
.\telegram-checkin.exe --inspect-bundle cloud-bundle.zip

# Or build a lock-free Windows Cloud-Ready archive (app + offline sessions + auto-adapt & boot autostart scripts)
.\telegram-checkin.exe --pack-cloud-ready TelegramCheckin-Cloud-Ready.zip --app-dir .\ --no-messager
```

### 2. Windows Cloud Server

- **Cloud-Ready Package**: Extract to an ASCII path (e.g., `C:\TelegramCheckin`) and run `Start-GUI.bat` (auto-clears dead loopback proxies, caps concurrency for VM RAM, and enables low-resource mode). Use `Run-Headless-Service.bat` for headless hosting, and run `Install-AutoStart-Task.bat` as Administrator for unattended boot autostart without the 72-hour task limit.
- **Standalone Package**: Extract `windows-x64.zip`, then upload `cloud-bundle.zip` in the Web UI or execute `.\telegram-checkin.exe --import-data cloud-bundle.zip`.

### 3. Linux Cloud Server One-Command Setup (Ubuntu 22.04 / 24.04)

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
# Installs headless Chromium (--only-shell), imports the bundle, runs diagnostics, and sets up systemd (add --swap 2048 on 1-2 GB VMs)
sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
```

Access the remote console securely via SSH port forwarding: `ssh -L 8577:127.0.0.1:8577 user@server`. See **[Cloud Deployment Guide](docs/CLOUD.md)** (Chinese) and **[Configuration & Verdict Reference](docs/CONFIGURATION.md)** (Chinese) for full operations details.

---

## Security, Authorization & Data Isolation

### Control-Plane Network & Auth Hardening

- **Loopback by Default**: Binds to `127.0.0.1:8577` by default. Any non-loopback listener (`0.0.0.0`, `::`, LAN IP) refuses to start without a valid `gui_token` or `CHECKIN_GUI_TOKEN`.
- **End-to-End Request Guards**: All API endpoints, uploads, previews, and downloads require `X-Token` and `X-Requested-With`, backed by cross-site `Origin` / `Sec-Fetch-Site` CSRF checks, loopback `Host` allowlists, `0o600` secret file permissions on Unix, and full proxy credential redaction.

### Hybrid Ed25519 Authorization Gate (Group Messaging Only)

- **Strictly Decoupled from Check-Ins**: Daily scheduled check-ins, read-only rechecks, probes, lossless draft protection, and notifications remain **permanently unrestricted**. Only automatic group messaging enforces account authorization.
- **Offline Verification & Dual Gates**: Uses zero-dependency RFC 8032 Ed25519 offline tokens (`TCML1`) bound to real Telegram numeric UIDs, paired with low-frequency ETag-cached signed revocation sync and monotonic clock-rollback guards. A built-in pure-Python Chromium LevelDB reader automatically resolves numeric UIDs offline from logged-in profiles, while runtime Gate B verifies the live signed-in UID before dispatching any message.

### Data Directories & Persistent Files

Source checkouts store data in the repository root; standalone packages isolate user data in OS user directories (override via `--home` or `CHECKIN_HOME`):

- **Windows**: `%LOCALAPPDATA%\TelegramCheckin`
- **Linux**: `~/.local/share/telegram-checkin` (respects `XDG_DATA_HOME`)
- **macOS**: `~/Library/Application Support/TelegramCheckin`

| Path | Purpose & Handling |
| --- | --- |
| `config.yaml` / `.bak` | Accounts, chat rules, proxies, schedule, and global settings (auto-backed up) |
| `data/web_profiles/` | Per-account Chromium login profiles, draft backups, and `.uid.json` caches |
| `state.json` / `.bak` | Same-day anti-resend ledger, verdicts, and recheckable message evidence |
| `data/secrets.json` | Private ServerChan `SendKey` (never echoed, logged, or exported into public repos) |
| `data/messager.json` / `messager-state.json` | Messaging presets, resume checkpoints, sliding-window timestamps, and pending deletes |
| `data/corpus_txt/` | Uploaded large `.txt` corpus files (synced in migration bundles when messaging is included) |
| `data/local-corpus.json` | Optional device-local private categorized corpus (never included in source or migration bundles) |
| `data/messager-license.json` | Imported offline `TCML1` messaging tokens and backup |
| `history/YYYY-MM.csv` & `logs/` | Check-in CSV history, rotating logs (5 MB × 3), and capture diagnostics |

> [!IMPORTANT]
> Your data directory and exported migration bundles contain live Telegram browser sessions, `config.yaml`, and `SendKey`. Treat them as secrets and never upload them to any public repository.

---

## CLI Reference

Invoke via `python app.py` from source, `./telegram-checkin` on Linux/macOS, or `.\telegram-checkin.exe` on Windows.

### Run, Schedule & Read-Only Inspection

| Flag | Description |
| --- | --- |
| *(none)* / `--gui` | Start the Web Workbench and built-in scheduler (`127.0.0.1:8577` by default) |
| `--schedule` | Run the headless CLI scheduler daemon (mutually exclusive with `--gui`) |
| `--run` | Execute one check-in round and exit (add `--account <name>` for a single account) |
| `--recheck` | Read-only recheck for today's unconfirmed chats without resending (`--account` supported) |
| `--probe` | Read-only verification of login status, target chats, and forum topics (sends nothing) |
| `--login <account>` | Open a desktop browser window to sign in a saved account via QR code |
| `--status` | Instant offline JSON snapshot of version, login status, today's counts, schedule, and auth |
| `--doctor [--browser] [--network]` | Diagnose environment, permissions, timezone DB, headless browser launch, and Telegram latency |
| `--notify-test` | Send a ServerChan WeChat preview from saved results without running check-ins |
| `--selftest` | Run offline pure-logic self-tests without network or browser access |
| `--home <dir>` / `--version` | Override persistent data root (equivalent to `CHECKIN_HOME`) / print version |

### Browser Setup, Cloud Migration & Updates

| Flag | Description |
| --- | --- |
| `--install-browser [--only-shell \| --no-shell] [--if-missing]` | Install Chromium (`--only-shell` for headless Linux; `--no-shell` for single-kernel desktop) |
| `--install-browser-deps` | Install Linux Chromium system dependencies (`root` / `sudo` required) |
| `--export-data <path> [--no-messager] [--no-history]` | Export an offline cross-platform migration bundle (`.zip`) |
| `--import-data <path> [--no-cloud-adapt] [--headless]` | Verify and atomically import a migration bundle with host auto-adaptation |
| `--inspect-bundle <path>` | Read-only SHA-256 verification and content summary of a migration bundle |
| `--adapt-cloud [--headless]` | Idempotently adapt host proxy, browser channel, low-resource mode, and concurrency limits |
| `--pack-cloud-ready <path> [--app-dir <dir>] [--with-browser]` | Build a lock-free Windows Cloud-Ready deployment zip (optionally bundling one browser kernel) |
| `--check-update` / `--update` | Check, verify, and apply the latest GitHub Release update (lock-free external swapper on Windows) |

---

## FAQ

<details>
<summary><strong>What do Confirmed, Unconfirmed, and Failed mean? Should I resend Unconfirmed items?</strong></summary>

- **Confirmed**: Verified reply, popup, or button update attributed to your account (or completed via a shared system).
- **Unconfirmed**: Message was sent, but no attributed result has been captured yet. **Always run Read-Only Recheck first** instead of blindly resending.
- **Failed**: Navigation, permission, or interaction error; pre-send failures are separated from post-send failures so sent chats are not double-sent.

</details>

<details>
<summary><strong>Do I need a proxy or VPN? What if a cloud VM still reports connection issues?</strong></summary>

The host must be able to reach Telegram Web. Telegram Checkin auto-detects OS proxies (including Windows multi-user registry, PAC, and WinHTTP), environment variables, and common local ports, supports global or per-account proxies, and provides a one-click Telegram / GitHub tester. When needed, enable **Skip pre-launch proxy preflight (`skip_proxy_preflight`)** in Global Settings to hand connections directly to Chromium.

</details>

<details>
<summary><strong>Will my unfinished Telegram drafts be overwritten?</strong></summary>

No. Existing input drafts are backed up and cleared before acting, then restored to the exact account, chat, and forum topic after success, failure, or cancellation so Telegram saves them to the cloud. If safe restoration cannot be verified, the local backup is kept with a visible warning.

</details>

<details>
<summary><strong>How do I upgrade without losing sessions or configuration?</strong></summary>

Use the one-click updater under **Schedule & Notifications** (verifies `.sha256` and file manifests, swaps atomically—via a detached lock-free swapper with rollback on Windows—and restarts cleanly), or exit the app and replace the program folder. Standalone builds isolate user data in OS user directories, so upgrades never touch your sessions or settings.

</details>

<details>
<summary><strong>What if <code>/m</code> on a phone shows <code>net::ERR_CONNECTION_REFUSED</code>?</strong></summary>

1. **Enable LAN/External Listening**: The console listens on `127.0.0.1:8577` by default. Open **Mobile Remote (`手机遥控`)** on desktop and click **Enable LAN Access & Restart** to switch to `0.0.0.0` with an auto-generated `gui_token` (if locked by `CHECKIN_GUI_HOST` under systemd, edit `/etc/telegram-checkin.env` and restart the service).
2. **Public IP, Firewall & Proxies**: Cloud VMs usually expose only private VPC IPs (`10.x` / `172.x`) on local NICs—use **Detect Public IP → Save as Default** (`gui_public_url`) in the modal, open `8577/tcp` in both the OS firewall and cloud security group, prefer system-proxy mode over full TUN on servers, and bypass the target IP in any phone proxy/VPN.

</details>

<details>
<summary><strong>Why does automatic group messaging require authorization? Does it affect check-ins?</strong></summary>

Check-ins are completely unaffected. Daily scheduled check-ins, read-only rechecks, draft protection, and WeChat notifications remain permanently free and unrestricted. Only automatic group messaging enforces hybrid Ed25519 offline token + signed revocation checks bound to your Telegram numeric UID. Logged-in profiles automatically read their numeric UID offline from local Chromium LevelDB storage, so importing a `TCML1` token activates immediately without launching a browser.

</details>

<details>
<summary><strong>Can I run scheduled check-ins for the same account on multiple machines?</strong></summary>

No. Running active daily schedules for the same account on multiple hosts simultaneously causes session conflicts and duplicate sends. Disable the schedule on your previous device after migrating to a cloud server.

</details>

---

## Documentation & License

**[Configuration & Verdict Reference](docs/CONFIGURATION.md)** (Chinese) · **[Cloud Deployment Guide](docs/CLOUD.md)** (Chinese) · **[Changelog](CHANGELOG.md)** (Chinese) · **[CC BY-NC 4.0 License](LICENSE)**

Licensed under **[Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](LICENSE)** (Attribution-NonCommercial; commercial use is prohibited). Telegram Checkin is an independent open-source project and is not affiliated with Telegram.
