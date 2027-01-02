<div align="center">
  <img src="docs/assets/icon.svg" width="72" alt="Telegram Checkin icon">

  <h1>Telegram Checkin</h1>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong>
  </p>

  <p><strong>API-free multi-account Telegram auto check-in tool</strong></p>
  <p>Sign in once via QR code. Includes a clean web workbench, mobile remote control, and 24/7 cloud server automation.</p>

  <p>
    <a href="#download--quick-start"><strong>Download v1.20.0</strong></a> ·
    <a href="#highlights">Highlights</a> ·
    <a href="#screenshots">Screenshots</a> ·
    <a href="#cloud-deployment--migration">Cloud Deploy</a> ·
    <a href="#common-commands">Commands</a> ·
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

  <p><sub>All screenshots use anonymous sample data · Built-in light and dark themes</sub></p>
</div>

---

## Highlights

- **No API Keys Required**: Drives isolated Telegram Web sessions directly—no `api_id` or `api_hash` needed. Supports desktop QR sign-in, headless web QR + 2FA sign-in, and offline session migration.
- **Flexible Check-In Modes**: Supports text, slash commands, command + inline button, button-only, image + caption, image-only, and multi-step chains across groups, channels, private bots, and forum topics, plus shared check-in groups to prevent duplicate triggers.
- **Anti-Resend & Read-Only Rechecks**: Separates verdicts into **Confirmed**, **Unconfirmed**, and **Failed**, trusting only replies or popups attributed to your account. When a reply arrives late, run a read-only recheck instead of resending.
- **Lossless Draft Protection**: Backs up any unfinished draft in the chat input before acting and restores it to the exact account, chat, and forum topic afterward—even on failure or cancellation. If safe restoration cannot be verified, the local backup is kept with a clear notice.
- **Unattended Scheduling & Notifications**: Daily scheduling in any timezone, catch-up runs, low-resource mode for 1–2 GB cloud VMs, ServerChan WeChat summaries, and one-click in-app updates.
- **Mobile Remote & Scheduled Group Messaging**: Manage everything from a phone browser at `/m` via QR code, with optional multi-account scheduled group messaging, per-minute rate limits, inline paused edits, and verified auto-delete.

---

## Download & Quick Start

Current release: **v1.20.0**. A standalone **Windows x64** build is available with no Python installation required (only a one-time Chromium download). Linux and macOS users can run from the source archive or `git clone` with Python 3.11+.

| Platform | Download | Checksum |
| --- | --- | --- |
| **Windows x64 Standalone** | [`telegram-checkin-v1.20.0-windows-x64.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0-windows-x64.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0-windows-x64.zip.sha256) |
| **Source Archive (All Platforms)** | [`telegram-checkin-v1.20.0.zip`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0.zip) | [`.sha256`](https://github.com/ElmaTony/telegram-checkin/releases/download/v1.20.0/telegram-checkin-v1.20.0.zip.sha256) |

[Latest Release](https://github.com/ElmaTony/telegram-checkin/releases/latest) · [All Releases](https://github.com/ElmaTony/telegram-checkin/releases)

<details>
<summary>Verify SHA-256 checksums</summary>

```powershell
# Windows (PowerShell)
Get-FileHash .\telegram-checkin-v1.20.0-windows-x64.zip -Algorithm SHA256
```

```bash
# Linux / macOS
sha256sum -c telegram-checkin-v1.20.0.zip.sha256
# On macOS you can also run: shasum -a 256 -c telegram-checkin-v1.20.0.zip.sha256
```

</details>

### 1. Launch the Workbench

Extract the Windows standalone archive while keeping its folder structure intact, install the browser kernel once, and start the app:

```powershell
.\telegram-checkin.exe --install-browser --no-shell
.\telegram-checkin.exe
```

Open **[http://127.0.0.1:8577](http://127.0.0.1:8577)** in your browser, or open **Mobile Remote** in the topbar to scan and control from **`/m`** on your phone.

<details>
<summary>Run from source (Linux / macOS / Windows, Python 3.11+)</summary>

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
# On Linux, if browser system libraries are missing: sudo .venv/bin/python -m playwright install-deps chromium
.venv/bin/python app.py
```

</details>

### 2. Four Steps to Get Started

1. **Add & Sign In**: Create an account under **Accounts & Rules**, save, and sign in via QR code (or import an offline migration bundle).
2. **Pick Chats & Rules**: Select target groups, channels, or bots from your chat list (forum topics load automatically) and configure text, button, or image actions.
3. **Run & Inspect**: Trigger a check-in or read-only probe from the **Workbench** and review bot replies, verdicts, and draft status in the side panel.
4. **Enable Daily Schedule**: Set your daily trigger time and timezone under **Schedule & Notifications**, and optionally add a ServerChan `SendKey` for WeChat summaries.

> [!NOTE]
> Your host needs network or proxy access to Telegram Web. The app auto-detects OS and common local proxies, and also supports custom global or per-account proxies with a built-in connectivity tester.

---

## Screenshots

### Schedule, Cloud Ops & Notifications

<img src="docs/assets/automation.png" width="880" alt="Schedule and cloud configuration view">

<details>
<summary>Expand: Forum Topic Picker</summary>

<br>

<img src="docs/assets/topic-picker.png" width="880" alt="Forum topic picker dialog">

</details>

---

## Cloud Deployment & Migration

Move already signed-in accounts and rules from your computer to a Windows or Linux cloud VM without scanning QR codes again, tuned for 1–2 GB RAM instances.

1. **Export a migration bundle locally**:
   ```powershell
   .\telegram-checkin.exe --export-data cloud-bundle.zip --no-messager --no-history
   ```
   You can also export directly from the **Schedule & Notifications** page, or use `--pack-cloud-ready` to build a self-contained Windows cloud zip with autostart scripts.
2. **Deploy on your cloud server**:
   - **Windows VM**: Extract the standalone build, upload `cloud-bundle.zip` in the Web UI (or run `.\telegram-checkin.exe --import-data cloud-bundle.zip`), and click the one-click low-spec cloud preset.
   - **Linux VM (Ubuntu 22.04 / 24.04)**: Use the one-command installer to set up headless Chromium, import your bundle, and register a systemd service:
     ```bash
     curl -fsSL https://github.com/ElmaTony/telegram-checkin/raw/main/deploy/install-cloud.sh -o install-cloud.sh
     sudo bash install-cloud.sh --swap 2048 --bundle /tmp/cloud-bundle.zip
     ```
3. **Remote Access**: Forward the console over SSH (`ssh -L 8577:127.0.0.1:8577 user@server`), or set an access token to use `/m` from your phone.

For detailed setup and troubleshooting, see the **[Cloud Deployment Guide](docs/CLOUD.md)** (Chinese).

---

## Common Commands

Use `python app.py` when running from source, or `.\telegram-checkin.exe` / `./telegram-checkin` for standalone builds.

| Command | Description |
| --- | --- |
| *(none)* / `--gui` | Start the Web Workbench and built-in scheduler (`http://127.0.0.1:8577`) |
| `--schedule` | Run the headless background scheduler only (do not run alongside `--gui`) |
| `--run [--account name]` | Run one check-in round immediately and exit |
| `--recheck [--account name]` | Read-only recheck for today's unconfirmed chats without resending |
| `--probe [--account name]` | Read-only check for login status, target chats, and forum topics |
| `--status` | Print an instant offline JSON summary of version, accounts, and today's progress |
| `--doctor [--browser] [--network]` | Diagnose environment health, headless browser launch, and Telegram reachability |
| `--install-browser [--only-shell \| --no-shell]` | Install Chromium (`--only-shell` for headless servers, `--no-shell` for desktop) |
| `--export-data` / `--import-data` | Export or import cross-platform offline migration bundles |
| `--check-update` / `--update` | Check for and apply the latest GitHub Release update |
| `--home <dir>` | Use a custom data storage directory |

See the **[Configuration & Verdict Reference](docs/CONFIGURATION.md)** (Chinese) for full options and matching rules.

---

## Data Storage & Security

- **Isolated User Data**: Standalone builds keep your config, browser sessions, ledgers, and history in OS user directories so upgrades never overwrite personal data (source checkouts use the repository folder; both support `--home`):
  - **Windows**: `%LOCALAPPDATA%\TelegramCheckin`
  - **Linux**: `~/.local/share/telegram-checkin`
  - **macOS**: `~/Library/Application Support/TelegramCheckin`
- **Remote Access Guard**: Listens on `127.0.0.1:8577` by default. Any non-local listener requires an access token before starting.
- **Group Messaging Authorization**: Daily check-ins, read-only rechecks, draft protection, and WeChat notifications are **permanently unrestricted**. Offline account authorization applies only to automatic group messaging.

> [!IMPORTANT]
> Your data directory and exported migration bundles contain live Telegram browser sessions, rules, and notification keys. Keep them private and never upload them to any public repository.

---

## FAQ

<details>
<summary><strong>What do Confirmed, Unconfirmed, and Failed mean? Should I resend Unconfirmed items?</strong></summary>

- **Confirmed**: A verified reply, popup, or shared-system completion has been attributed to your account; it will be skipped for the rest of the day.
- **Unconfirmed**: The message was sent, but no attributed result has been captured yet. **Run Read-Only Recheck first** before deciding to resend.
- **Failed**: A navigation, permission, mute, or network error occurred. Pre-send failures can be retried safely without duplicating sent messages.

</details>

<details>
<summary><strong>Do I need a proxy or VPN?</strong></summary>

Your machine must be able to reach Telegram Web. The app automatically detects system proxies and common local proxy ports, and lets you configure global or per-account proxies with a one-click connectivity test. If your proxy setup triggers false preflight blocks, enable **Skip pre-launch proxy preflight** in Global Settings.

</details>

<details>
<summary><strong>Will unfinished drafts in Telegram chats be lost?</strong></summary>

No. Existing input drafts are backed up and cleared before acting, then restored to the exact account, chat, and forum topic after success, failure, or cancellation so Telegram syncs them back to the cloud. If safe restoration cannot be confirmed, the local backup is kept with a warning.

</details>

<details>
<summary><strong>How do I upgrade without losing sessions or settings?</strong></summary>

Use the one-click updater under **Schedule & Notifications** (which verifies checksums, restarts cleanly, and rolls back on failure), or close the app and replace the program folder. User data is stored separately in standalone builds.

</details>

<details>
<summary><strong>Why can't my phone connect to <code>/m</code>?</strong></summary>

1. The console listens only on localhost by default. Click **Mobile Remote** on the desktop topbar and use the built-in button to enable LAN access with an auto-generated access token.
2. On cloud servers, make sure port `8577` is open in the OS firewall and cloud security group, and use **Detect Public IP** inside the Mobile Remote dialog to save your public address. If your phone runs a VPN/proxy, add the server IP to its bypass list.

</details>

<details>
<summary><strong>Can I run scheduled check-ins for the same account on multiple machines?</strong></summary>

No. Running active daily schedules for the same account on two hosts at once causes session conflicts and duplicate sends. Turn off the schedule on your old machine after moving to a cloud server.

</details>

---

## Documentation & License

**[Configuration Reference](docs/CONFIGURATION.md)** (Chinese) · **[Cloud Deployment Guide](docs/CLOUD.md)** (Chinese) · **[Changelog](CHANGELOG.md)** (Chinese) · **[CC BY-NC 4.0 License](LICENSE)**

Licensed under **[Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](LICENSE)** (Attribution-NonCommercial; commercial use is prohibited). Telegram Checkin is an independent open-source project and is not affiliated with Telegram.
