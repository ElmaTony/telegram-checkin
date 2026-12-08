<div align="center">
  <img src="docs/assets/icon.svg" width="76" alt="Telegram Checkin icon">

  <h1>Telegram Checkin</h1>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong>
  </p>

  <p><strong>A multi-account Telegram Web check-in workbench for desktop, Windows &amp; Linux cloud servers</strong></p>
  <p>No API ID or API Hash required — includes an end-to-end cloud automation pipeline, read-only evidence recheck, lossless draft recovery, and WeChat (ServerChan) summaries.</p>

  <p>
    <a href="#installation"><strong>Download v1.6.5</strong></a> ·
    <a href="#key-features">Key Features</a> ·
    <a href="#screenshots">Screenshots</a> ·
    <a href="#quick-start">Quick Start</a> ·
    <a href="#safety--verification">Safety</a> ·
    <a href="docs/CLOUD.md">Cloud Deployment</a> ·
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

  <p><sub>Anonymous sample data shown · Built-in Telegram Sky light &amp; night themes</sub></p>
</div>

---

## Key Features

| Feature | Description |
| --- | --- |
| **Multi-Account & Full Chat Coverage** | Supports standard groups, read-only channels, private bots, and **Forum Topics** with automatic topic detection, virtualized topic-list scrolling, and **multi-select batch check-in / read-only recheck** across accounts on the Workbench. |
| **Six Check-in Methods & Multi-Step Flows** | Supports text, command, button-only, command + multi-level buttons, image + text, image-only, chained actions, randomized messages, `{n}` / `X` numeric wildcards, and **shared check-in groups** with primary-first propagation. |
| **Evidence-Based Anti-Resend** | Monitors bot replies, modal popups, non-modal toasts, and inline button edits (preserving ephemeral bubbles and immediate command-deletion evidence via non-destructive `MutationObserver` capture while prioritizing explicit result keywords) to distinguish **Success**, **Unconfirmed**, and **Failed**. Already-sent or uncertain targets use read-only recheck before any resend. |
| **Lossless Draft Preservation** | Backs up and clears existing Telegram drafts before sending, then restores them to the exact account, chat, and topic on completion, failure, or cancellation; keeps a local backup with a warning if safe restoration cannot be verified. |
| **Anti-Flood Group Messager** | Supports **true per-account parallel messaging** (`messager_max_concurrency` `1–10`, default `3`, automatic due-reservation queueing on same-account overlap, isolated per-account scanning & delete cleanup, staggered browser launch, releasing concurrency slots during inter-batch rests, and independent or global pause/resume/stop/continue); auto-loads saved presets at the top with optional **Join Check-in Task** linking (tasks with `once`/`daily`/`weekly` reservations or specific time windows strictly honor their scheduled times and never fire prematurely right after check-in); decouples whole-scheme reservations from specific sub-window tasks with minimum count guarantees (`min_count`) and end-to-end ETA previews; supports up to `5000` messages, `500`-message batches, and `5000` custom corpus lines (zero built-in text in public source; edit directly, split paragraphs, import `.txt`, or load private categories from local `data/local-corpus.json` with `3000`-line cross-run deduplication), official Telegram rate-limit circuit breakers with **ServerChan** alerts, and 8-lock verified delayed auto-deletion across supergroup offset IDs and Web K 2.0 ligature menus. |
| **End-to-End Cloud Pipeline & Auto-Updater** | Streamlined Schedule & Notifications view with a **6-stage unattended pipeline** (cooperative Messager lock-yield → main check-in round → safe auto-retry strictly for 0-sent transient timeouts → delayed read-only recheck for unconfirmed sends → WeChat summary push → automatic Messager resume & check-in-linked dispatch) plus self-healing scheduler lock takeover; includes a **Low-Resource Browser Mode** tailored for low-spec Windows/Linux cloud VMs (disables software GPU, auto-playing chat video/sticker decoding, and RDP occlusion throttling while capping renderer processes and disk caches) and mtime-cached zero-I/O status polling; features a `.sha256` & manifest-verified auto-updater with single-instance lock protection, keep-alive connection draining, and seamless self-restart across `systemd` and Windows/Linux processes. |
| **Cloud Migration & Remote QR Login** | Supports **remote Web UI QR + 2FA password sign-in** on headless cloud hosts, one-click Web bundle upload/import, and **one-click environment, Telegram network & cloud-readiness diagnostics**; exports deduplicated, slimmed offline migration bundles in parallel (`--export-data`, supporting `--no-messager` and `--no-history`) plus lock-free **Cloud-Ready deployment zips** (`--pack-cloud-ready`); `--import-data` and `--adapt-cloud` automatically strip dead loopback proxies, unavailable browser channels, and unsafe concurrency settings across both Linux and Windows cloud hosts, while supporting single-kernel `--only-shell` / `--no-shell` Chromium installs. |

---

## Screenshots

### Schedule & Notifications
<img src="docs/assets/automation.png" width="880" alt="Schedule and notifications view">

<details>
<summary>Expand: Forum Topic Picker Dialog</summary>

<br>

<img src="docs/assets/topic-picker.png" width="880" alt="Forum topic picker dialog">

</details>

---

## Installation

### Option 1: Standalone Packages (Recommended, No Python Required)

Download the archive for your platform from **[Latest Release](https://github.com/ElmaTony/telegram-checkin/releases/latest)** and keep the extracted directory intact (verify with the matching `.sha256` file):

| Platform & Architecture | Package |
| --- | --- |
| Windows x64 | `telegram-checkin-v*-windows-x64.zip` |
| macOS Apple Silicon | `telegram-checkin-v*-macos-arm64.tar.gz` |
| macOS Intel | `telegram-checkin-v*-macos-x64.tar.gz` |
| Linux x64 | `telegram-checkin-v*-linux-x64.tar.gz` |
| Linux ARM64 | `telegram-checkin-v*-linux-arm64.tar.gz` |

Install Chromium once, then launch the workbench:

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

Open **[http://127.0.0.1:8577](http://127.0.0.1:8577)** in your browser.

> [!NOTE]
> Network access to Telegram Web is required. On Linux, run `sudo ./telegram-checkin --install-browser-deps` if browser system libraries are missing. macOS packages are currently unsigned and unnotarized.

### Option 2: Run from Source (Python 3.11+)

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

On Linux, use `playwright install --with-deps chromium` to install system browser libraries. On Windows, you can double-click `start_gui.bat` for daily launches.

### Common CLI Flags

| Flag | Description |
| --- | --- |
| *(none)* / `--gui` | Start the local Web UI and built-in scheduler (`http://127.0.0.1:8577`) |
| `--run` | Run check-ins immediately (combine with `--account <name>` for a single account) |
| `--recheck` | Run a read-only feedback recheck for today's unconfirmed chats (supports `--account <name>`) |
| `--probe` | Verify account login and target chat readiness read-only (supports `--account <name>`) |
| `--schedule` | Run the daily scheduler in headless CLI mode without starting the Web UI |
| `--login <account>` | Open a visible browser window to scan and sign in to Telegram Web (headless servers can use Web UI remote QR + 2FA login directly) |
| `--install-browser` | Download Chromium (add `--only-shell` on headless servers to save ~200 MB, or `--no-shell` for single-kernel desktop) |
| `--doctor --browser` | Verify bundled assets, writable data directory, timezone database, and Chromium launch (add `--network` to test Telegram Web connectivity) |
| `--status` | Print a fast offline JSON snapshot of local version, account sign-in markers, staged sessions, today's counts, scheduler, and Messager state |
| `--notify-test` | Send a ServerChan test notification from saved results (no check-in triggered) |
| `--export-data <path>` | Export a slimmed, SHA-256 deduplicated offline migration bundle (`.zip`; supports `--no-messager` and `--no-history`) |
| `--import-data <path>` | Verify SHA-256 manifest and import a cloud bundle (auto-adapts dead loopback proxies, browser channels & low-RAM caps on Linux/Windows) |
| `--inspect-bundle <path>` | Verify bundle checksums read-only and print an account/session summary |
| `--adapt-cloud` | Idempotently adapt config for the current cloud host (dead loopback proxy, headless flags, low-RAM concurrency cap) |
| `--pack-cloud-ready <path>` | Build a clean, lock-free standalone Cloud-Ready deployment zip (add `--with-browser` to embed a single browser kernel) |
| `--check-update` / `--update` | Check GitHub Releases and apply a checksum-verified in-place update preserving user data |
| `--home <path>` | Override the persistent data directory (same as `CHECKIN_HOME`) |

---

## Quick Start

1. **Add & Sign In**: Open **Accounts & Rules (`账号与规则`)**, add an account, save, then click **Login (`登录`)** and scan the Telegram Web QR code.
2. **Configure Chats**: Pick target groups, channels, or bots from your Telegram chat list, configure check-in methods and keywords, and pick the target topic for forum groups.
3. **Run & Inspect**: Trigger all accounts, a single account, a single chat, or **multi-selected chats across accounts** for batch check-in / batch recheck from **Workbench (`签到工作台`)**; enable browser visibility if you want to watch the run live.
4. **Schedule & Notify**: Configure daily run time, IANA timezone, account scope, and your ServerChan `SendKey` under **Schedule & Notifications (`定时与通知`)**, then send a test notification.

> The daily schedule is disabled by default; keep either the Web UI or `--schedule` running once enabled.

---

## Safety & Verification

| Status | Meaning & Recommended Action |
| --- | --- |
| **Success** | Confirmed feedback attributed to this account (or propagated from a shared check-in group). |
| **Unconfirmed** | A send occurred, but evidence is insufficient; use **Read-Only Recheck** before resending. |
| **Failed** | Navigation, topic lookup, sending, or button interaction failed; inspect the details first. |

- **Lossless Draft Recovery**: Existing drafts are backed up and cleared before sending, and restored afterward on success, failure, or cancellation; if safe restoration cannot be verified, the local backup is preserved with an explicit alert.
- **Anti-Resend & Risk Circuit-Breakers**: Already-sent or uncertain chats are never blindly re-sent, single-chat manual retries skip WeChat notifications to preserve daily push quotas, an interrupted scheduled run will not re-trigger on the same day, group slow-mode waits cooldown and resumes automatically while official Telegram restrictions (`FROZEN`, `PEER_FLOOD`, long/repeated `FLOOD_WAIT`) or restricted chats halt sends safely, and group chat messaging enforces ≥ `3`-second intervals and `30`-minute separation for standalone daily windows.

### Data Directory & Upgrades

Source installs store data in the repository directory, while standalone packages store persistent data separately (override with `--home` or `CHECKIN_HOME`):

| OS | Default Data Directory |
| --- | --- |
| Windows | `%LOCALAPPDATA%\TelegramCheckin` |
| macOS | `~/Library/Application Support/TelegramCheckin` |
| Linux | `~/.local/share/telegram-checkin` (respects `XDG_DATA_HOME`) |

> [!IMPORTANT]
> Your data directory stores `config.yaml`, Telegram browser profiles (`data/`), `data/secrets.json` (SendKey), state, and history. Never upload it publicly, and always stop the app and back up before upgrading.

---

## Cloud Deployment & Seamless Migration

Supports Ubuntu 22.04 / 24.04 (x64 & ARM64) with `deploy/install-cloud.sh` (defaults to safe loopback `127.0.0.1:8577` and sets service-user ownership for in-place auto-updates) as well as Windows GUI cloud servers (extract the standalone Windows package and import a `--no-messager` migration bundle without copying local private corpora); headless servers also support direct Web UI QR + 2FA login, Web bundle upload/import, and one-click environment/network diagnostics:

```bash
sudo bash deploy/install-cloud.sh --bundle /path/to/cloud-migration-bundle.zip
```

See **[docs/CLOUD.md](docs/CLOUD.md)** (Chinese) for the full deployment, migration, and SSH tunnel checklist.

---

## Documentation

**[Configuration Reference](docs/CONFIGURATION.md)** (Chinese) · **[Cloud Deployment](docs/CLOUD.md)** (Chinese) · **[Changelog](CHANGELOG.md)** (Chinese) · **[MIT License](LICENSE)**
