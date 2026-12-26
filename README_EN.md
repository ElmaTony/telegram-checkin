<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin icon">

  <h1>Telegram Checkin</h1>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong>
  </p>

  <p><strong>Multi-account Telegram Web automation workbench for check-ins and scheduled group messaging</strong></p>
  <p>No <code>api_id</code> or <code>api_hash</code> required. Sign in once via QR code and run 24/7 unattended on desktop or low-spec Windows &amp; Linux cloud servers.</p>

  <p>
    <a href="#download"><strong>Download v1.14.2</strong></a> ·
    <a href="#key-features">Features</a> ·
    <a href="#screenshots">Screenshots</a> ·
    <a href="#quick-start">Quick Start</a> ·
    <a href="#cloud-deployment">Cloud Deploy</a> ·
    <a href="#faq">FAQ</a> ·
    <a href="#cli-reference">CLI Reference</a> ·
    <a href="CHANGELOG.md">Changelog</a>
  </p>

  <p>
    <a href="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml"><img src="https://github.com/ElmaTony/telegram-checkin/actions/workflows/build.yml/badge.svg" alt="Build"></a>
    <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab" alt="Python 3.11+">
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-4a607a" alt="Windows | macOS | Linux">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-CC%20BY--NC%204.0-b45309" alt="CC BY-NC 4.0 License"></a>
  </p>

  <br>

  <img src="docs/assets/workbench.png" width="880" alt="Telegram Checkin workbench interface">

  <p><sub>All screenshots use anonymous fixture data · Built-in Apple Liquid Glass light &amp; night themes</sub></p>
</div>

---

## Key Features

| Need | How Telegram Checkin Solves It |
| --- | --- |
| **No API Credentials & Full Chat Support** | Automates Telegram Web K in a real browser with one-time QR sign-in; supports standard groups, read-only channels, private bots, and **Forum Topics** with automatic topic discovery, plus per-account/per-chat enable toggles and per-account proxies. |
| **Six Action Types & Shared Systems** | Supports text, slash commands, button-only, command + multi-step inline buttons, image + caption, image-only, and sequential multi-action chains; includes random message lines, numeric wildcard keywords, and **shared check-in systems** (one confirmed primary check-in completes the group). |
| **Evidence Attribution & Anti-Resend** | Anchors bot replies, modals, toasts, and button updates to message IDs and send timestamps to separate **Confirmed / Unconfirmed / Failed**; already-sent or uncertain chats default to read-only rechecks instead of blind resends. |
| **Lossless Cloud Draft Protection** | Automatically backs up and clears existing input drafts before acting, then restores them to the exact account, chat, and forum topic upon success, failure, or cancellation; keeps a local backup and warning if safe restoration cannot be verified. |
| **Unattended Schedule & WeChat Summaries** | Custom-timezone daily scheduler with ServerChan WeChat summaries that orchestrates **Messager yield → main check-in → safe retry for unsent transient failures → delayed read-only recheck → summary push → Messager resume & linked dispatch**. |
| **Unified Liquid Glass & Mobile `/m`** | Desktop `/` and mobile `/m` share a four-tier Liquid Glass spatial hierarchy and light/dark/system optical material system (featuring dual high-res SVG refraction maps with subtle RGB dispersion, dome-glint press micro-expansion, dynamic tilt-angle 1px Fresnel rim highlights, spring micro-feedback, smooth specular fade, and reduced-motion/no-blur fallbacks). Topbar includes an offline SVG QR modal with public-IP probing (`gui_public_url`), validated `gui_host`, CSRF/Host/proxy-redacted management guards, and deferred listener reloads, while `/m` adds resend confirmation sheets, full error/draft warning/candidate reply details, flicker-free incremental log/ETA updates, 2FA poll-epoch guards, and polling-safe drafts. |
| **Parallel Messaging & UID Auth Gate** | Independent per-account concurrent messaging with **hybrid Ed25519 offline token + async signed revocation verification and dual-gate real Telegram UID checks** (automatically reads local Chromium LevelDB profiles offline so upgrades/token imports match logged-in accounts immediately without blocking check-ins), **scheme-level `max_per_minute` (60s sliding-window cap)** and **`stop_time`**, inline paused edits, multi-file `.txt` corpora, and anti-flood breakers. |

```mermaid
flowchart LR
    A["1. Punctual Trigger + Yield"] --> B["2. Bounded Parallel Check-in"]
    B --> C["3. Retry Unsent Failures"]
    C --> D["4. Delayed Read-Only Recheck"]
    D --> E["5. WeChat Summary Push"]
    E --> F["6. Resume + Linked Dispatch"]
```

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

## Download

Current stable release: **v1.14.2** (standalone archives bundle the full Python runtime—no separate Python installation required; the browser kernel is downloaded on first setup).

| Platform & Architecture | Standalone Archive | SHA-256 |
| --- | --- | --- |
| **Windows x64** | [`telegram-checkin-v1.14.2-windows-x64.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-windows-x64.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-windows-x64.zip.sha256) |
| **Linux x64** | [`telegram-checkin-v1.14.2-linux-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-x64.tar.gz.sha256) |
| **Linux ARM64** | [`telegram-checkin-v1.14.2-linux-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-linux-arm64.tar.gz.sha256) |
| **macOS Apple Silicon** | [`telegram-checkin-v1.14.2-macos-arm64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-arm64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-arm64.tar.gz.sha256) |
| **macOS Intel** | [`telegram-checkin-v1.14.2-macos-x64.tar.gz`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-x64.tar.gz) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2-macos-x64.tar.gz.sha256) |

[Release Source Archive](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2.zip) ([`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.14.2/telegram-checkin-v1.14.2.zip.sha256)) · [Latest Release](https://github.com/ElmaTony/telegram-checkin/releases/latest) · [All Releases](https://github.com/ElmaTony/telegram-checkin/releases)

<details>
<summary>Verify SHA-256 checksums</summary>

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
> Network access to Telegram Web is required. On Linux, run `sudo ./telegram-checkin --install-browser-deps` if browser system libraries are missing. macOS packages are currently unsigned/unnotarized and need to be allowed in System Settings on first launch.

---

## Quick Start

### 1. Install the Browser Kernel and Launch

Extract the archive for your platform while keeping the folder structure intact, install Chromium once, and start the workbench:

```powershell
# Windows (PowerShell) — single-kernel install
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

```bash
# macOS / Linux (add --only-shell on headless Linux servers to save disk space)
./telegram-checkin --install-browser
./telegram-checkin
```

Open **[http://127.0.0.1:8577](http://127.0.0.1:8577)** in your browser, or access **`/m`** on your phone (scan via the desktop topbar mobile QR button).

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

1. **Add & Sign In Accounts**: Add an account under **Accounts & Rules (`账号与规则`)** and save; sign in via a local browser window, headless Web UI remote QR + 2FA login, or an imported migration bundle.
2. **Pick Chats & Rules**: Select target groups, channels, or bots directly from your Telegram dialog list (forum groups list topics automatically), then configure actions and optional custom keywords.
3. **Run & Inspect Evidence**: Trigger all pending chats, a single account, or multi-selected batch check-in / read-only recheck on the **Workbench (`签到工作台`)**, and inspect replies and message IDs in the detail pane.
4. **Enable Automation**: Turn on the daily schedule and timezone under **Schedule & Notifications (`定时与通知`)** (or apply the one-click **Low-Spec Cloud Preset**), add your ServerChan `SendKey`, and send a test push.

---

## Cloud Deployment

Migrate signed-in Telegram sessions from your desktop to a **Windows** or **Linux** cloud server (optimized for 1–2 GB RAM VMs) completely offline without re-scanning QR codes while keeping same-day anti-resend records:

### 1. Export a Slimmed Bundle Locally

```powershell
# Export only offline auth sessions & check-in rules (excludes corpus & CSV history; typically tens of KB)
.\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history

# Or build an all-in-one Windows Cloud-Ready archive (app + sessions + auto-adapt & boot autostart scripts)
.\telegram-checkin.exe --pack-cloud-ready TelegramCheckin-Cloud-Ready.zip --app-dir .\ --no-messager
```

### 2. Windows Cloud Server

- **Cloud-Ready Zip**: Extract to an ASCII path (e.g. `C:\TelegramCheckin`) and run `Start-GUI.bat` (auto-adapts low-RAM concurrency, low-resource mode, and proxy detection). Use `Run-Headless-Service.bat` for headless hosting, and run `Install-AutoStart-Task.bat` as Administrator to register unattended boot autostart.
- **Standalone Package**: Extract `windows-x64.zip`, then upload `cloud-bundle.zip` in the Web UI or run `.\telegram-checkin.exe --import-data cloud-bundle.zip`.

### 3. Linux Cloud Server One-Command Setup (Ubuntu 22.04 / 24.04)

```bash
curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
# Installs headless Chromium, imports the bundle, runs diagnostics, and sets up systemd (add --swap 2048 on 1-2 GB VMs)
sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
```

Access the remote console securely via SSH port forwarding: `ssh -L 8577:127.0.0.1:8577 user@server` (non-loopback bindings require `CHECKIN_GUI_TOKEN`). See **[Cloud Deployment Guide](docs/CLOUD.md)** (Chinese) for full details.

---

## FAQ

<details>
<summary><strong>What do Confirmed, Unconfirmed, and Failed mean? Should I resend Unconfirmed items?</strong></summary>

- **Confirmed**: Verified reply, popup, or button update attributed to your account (or completed via a shared check-in system).
- **Unconfirmed**: A message was sent, but no conclusive attributed feedback was captured yet. **Always run Read-Only Recheck first** instead of blindly resending.
- **Failed**: Navigation, permission, or interaction error; the workbench distinguishes pre-send failures from post-send failures so sent chats are not double-sent.

</details>

<details>
<summary><strong>Do I need a proxy or VPN? What if a cloud VM still reports connection issues?</strong></summary>

The host must be able to reach Telegram Web. Telegram Checkin automatically detects OS proxies, environment proxies, and common local proxy ports, supports global or per-account proxies, and includes a one-click Telegram / GitHub connectivity tester. If needed, you can also enable **Skip pre-launch proxy preflight** in Global Settings to hand connections directly to Chromium.

</details>

<details>
<summary><strong>Will my unfinished Telegram chat drafts be overwritten?</strong></summary>

No. Before acting in a chat, Telegram Checkin backs up and clears any existing draft, then restores it to the same account, chat, and forum topic after success, failure, or cancellation so Telegram saves it to the cloud. If safe restoration cannot be verified, the local backup is preserved with a clear warning.

</details>

<details>
<summary><strong>How do I upgrade without losing my sessions or settings?</strong></summary>

Use the one-click updater under **Schedule & Notifications** (verifies `.sha256` checksums and restarts cleanly), or exit the app and replace the program folder with the new archive. Standalone builds store user data and login sessions in an isolated OS user directory, so upgrades never overwrite your data.

</details>

<details>
<summary><strong>What if `/m` on Android shows `net::ERR_CONNECTION_REFUSED`?</strong></summary>

1. **Loopback-only binding**: By default, the Web UI listens on `127.0.0.1:8577` only. Open **Mobile Remote (`手机遥控`)** from the desktop top bar and click **Enable LAN Access & Restart** to switch to `0.0.0.0` with an auto-generated `gui_token` (changes save cleanly even while tasks are running, taking effect once idle or restarted; if locked by `CHECKIN_GUI_HOST` under systemd, edit `/etc/telegram-checkin.env` and restart the service).
2. **Cloud public IP, firewall & proxy**: Cloud VMs typically show only VPC private IPs (`10.x` / `172.x`) on NICs—use **Detect Public IP** and **Save as Default** (`gui_public_url`) in the modal, allow `8577/tcp` in both the OS firewall and cloud security group, prefer system-proxy mode over full TUN on Windows servers so inbound traffic isn't hijacked, and bypass local/target IPs in any phone VPN/proxy.

</details>

<details>
<summary><strong>Why does automatic group messaging require account authorization? Does it affect check-ins?</strong></summary>

Check-ins are completely unaffected. Daily scheduled check-ins, read-only rechecks, lossless draft protection, and notifications remain permanently free and unrestricted. Only automatic group messaging enforces hybrid **Ed25519 offline token + async signed revocation** verification bound to your real Telegram numeric UID. Logged-in profiles automatically read their numeric UID offline from local Chromium LevelDB storage, so pasting a `TCML1` token under **Group Messaging → Authorization Management** or upgrading activates authorized accounts immediately without needing a browser launch.

</details>

<details>
<summary><strong>Can I run scheduled check-ins for the same account on multiple machines?</strong></summary>

No. Running active daily schedules for the same account on multiple hosts simultaneously risks session conflicts and duplicate messages. Disable the schedule on your old machine after migrating to a cloud server.

</details>

---

## CLI Reference

| Flag | Description |
| --- | --- |
| *(none)* / `--gui` | Start the Web Workbench and built-in scheduler (`http://127.0.0.1:8577` by default) |
| `--schedule` | Run the headless CLI scheduler daemon (mutually exclusive with `--gui`) |
| `--run` | Execute one check-in round and exit (add `--account <name>` for a single account) |
| `--recheck` | Read-only recheck for today's unconfirmed chats without resending (`--account` supported) |
| `--probe` | Read-only check of sign-in status, target chats, and forum topics (sends nothing) |
| `--status` | Instant offline JSON snapshot of version, login status, today's counts, and schedule |
| `--doctor --browser --network` | Diagnose environment, permissions, timezone DB, headless browser, and Telegram latency |
| `--install-browser` | Install Chromium (`--only-shell` for headless Linux; `--no-shell` for single-kernel desktop) |
| `--export-data <path>` | Export an offline migration bundle (`.zip`; supports `--no-messager` & `--no-history`) |
| `--import-data <path>` | Verify integrity and import a migration bundle with automatic host adaptation |
| `--inspect-bundle <path>` | Read-only check of bundle integrity and contained accounts/sessions |
| `--adapt-cloud` | Auto-adapt proxy settings, browser channel, low-resource mode, and concurrency limits |
| `--pack-cloud-ready <path>` | Build a standalone Windows Cloud-Ready deployment zip (`--with-browser` optional) |
| `--check-update` / `--update` | Check, verify, and apply the latest GitHub Release update |
| `--notify-test` | Send a ServerChan WeChat preview using saved results without triggering check-ins |
| `--home <dir>` | Override the persistent data directory (equivalent to `CHECKIN_HOME`) |

---

## Data Storage and Security

Source installs default to the repository root; standalone packages isolate user data in OS user directories (overridable via `--home` or `CHECKIN_HOME`):

- **Windows**: `%LOCALAPPDATA%\TelegramCheckin`
- **Linux**: `~/.local/share/telegram-checkin` (respects `XDG_DATA_HOME`)
- **macOS**: `~/Library/Application Support/TelegramCheckin`

> [!IMPORTANT]
> Your data directory and exported migration bundles contain `config.yaml`, live Telegram browser sessions, `data/secrets.json` (SendKey), and check-in ledgers. Keep them private and never upload them to any public repository. Local private corpora (`data/local-corpus.json`) stay strictly on your device and are never included in source or migration bundles.

---

## Documentation and License

**[Configuration & Verdict Reference](docs/CONFIGURATION.md)** (Chinese) · **[Cloud Deployment Guide](docs/CLOUD.md)** (Chinese) · **[Changelog](CHANGELOG.md)** (Chinese) · **[CC BY-NC 4.0 License](LICENSE)**

Licensed under **[Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](LICENSE)** (NonCommercial use only with attribution). Telegram Checkin is an independent open-source project and is not affiliated with Telegram.
