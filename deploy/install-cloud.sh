#!/usr/bin/env bash
set -euo pipefail

# Telegram Checkin Linux 云端一键自动化部署脚本
# 支持 x86_64 (linux-x64) 与 aarch64 (linux-arm64)

DEFAULT_REPO_URL="https://github.com/ElmaTony/telegram-checkin"
REPO="${TELEGRAM_CHECKIN_REPO:-${DEFAULT_REPO_URL#https://github.com/}}"
INSTALL_DIR="/opt/telegram-checkin"
DATA_DIR="/var/lib/telegram-checkin"
SERVICE_USER="telegram-checkin"
ENV_FILE="/etc/telegram-checkin.env"
SERVICE_NAME="telegram-checkin"
GUI_HOST="127.0.0.1"
GUI_PORT="8577"
BUNDLE_PATH=""
TARGET_TAG=""
AUTO_START=1
WITH_TOKEN=0
FULL_BROWSER=0
SWAP_MB=0

usage() {
  cat <<'EOF'
用法: sudo bash install-cloud.sh [选项]

选项:
  --bundle <zip路径>      安装后立即导入从本机导出的 cloud-migration-bundle.zip
  --port <端口>           控制台监听端口（默认: 8577）
  --host <地址>           控制台监听地址（默认: 127.0.0.1；设置非回环地址时自动生成访问令牌）
  --public                便捷开启公网/局域网监听（等价于 --host 0.0.0.0，并自动生成访问令牌）
  --with-token            即使监听 127.0.0.1 也生成控制台访问令牌 CHECKIN_GUI_TOKEN
  --full-browser          下载完整版桌面 Chromium（默认仅装轻量无头内核 --only-shell，立省约 200 MB）
  --swap <MB>             当主机未启用 Swap 时自动创建指定 MB 的 /swapfile（如 --swap 2048 防低配主机 OOM）
  --install-dir <目录>    程序安装目录（默认: /opt/telegram-checkin）
  --home <目录>           配置、会话、历史数据目录（默认: /var/lib/telegram-checkin）
  --user <用户名>         运行服务的系统用户（默认: telegram-checkin）
  --version <标签>        指定版本如 v1.6.3（默认拉取最新正式版）
  --repo <owner/repo>     指定 GitHub 仓库（默认官方发行仓库）
  --no-start              仅安装配置，暂不启动 systemd 服务
  -h, --help              显示此帮助信息
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle) BUNDLE_PATH="${2:-}"; shift 2 ;;
    --port) GUI_PORT="${2:-}"; shift 2 ;;
    --host) GUI_HOST="${2:-}"; shift 2 ;;
    --public) GUI_HOST="0.0.0.0"; WITH_TOKEN=1; shift ;;
    --with-token) WITH_TOKEN=1; shift ;;
    --full-browser) FULL_BROWSER=1; shift ;;
    --swap) SWAP_MB="${2:-0}"; shift 2 ;;
    --install-dir) INSTALL_DIR="${2:-}"; shift 2 ;;
    --home) DATA_DIR="${2:-}"; shift 2 ;;
    --user) SERVICE_USER="${2:-}"; shift 2 ;;
    --version) TARGET_TAG="${2:-}"; shift 2 ;;
    --repo) REPO="${2:-}"; shift 2 ;;
    --no-start) AUTO_START=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage; exit 1 ;;
  esac
done

INSTALL_DIR="${INSTALL_DIR%/}"
DATA_DIR="${DATA_DIR%/}"
if [[ -z "$INSTALL_DIR" || "$INSTALL_DIR" == "/" || -z "$DATA_DIR" || "$DATA_DIR" == "/" ]]; then
  echo "INSTALL_DIR 与 DATA_DIR 不能为空或根目录" >&2
  exit 1
fi

if [[ $EUID -ne 0 ]]; then
  echo "请使用 root 或 sudo 运行此部署脚本" >&2
  exit 1
fi

ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64) TARGET="linux-x64" ;;
  aarch64|arm64) TARGET="linux-arm64" ;;
  *) echo "不支持的 CPU 架构: $ARCH（仅支持 x86_64 与 aarch64）" >&2; exit 1 ;;
esac

for cmd in curl tar sha256sum python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "缺少基础依赖命令: $cmd，请先安装后重试" >&2
    exit 1
  fi
done

if [[ -n "$BUNDLE_PATH" && ! -f "$BUNDLE_PATH" ]]; then
  echo "找不到指定的迁移数据包: $BUNDLE_PATH" >&2
  exit 1
fi

# 低配云主机内存与 Swap 检测 / 自动初始化
MEM_TOTAL_MB="$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)"
SWAP_TOTAL_MB="$(awk '/^SwapTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)"
if [[ "$SWAP_MB" =~ ^[0-9]+$ ]] && [[ "$SWAP_MB" -ge 256 ]] && [[ "$SWAP_TOTAL_MB" -lt 256 ]]; then
  if [[ ! -f /swapfile ]]; then
    echo "==> 检测到主机内存 ${MEM_TOTAL_MB} MB 且无活跃 Swap，正在创建 ${SWAP_MB} MB /swapfile..."
    (fallocate -l "${SWAP_MB}M" /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count="$SWAP_MB" status=none)
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
    if swapon /swapfile; then
      if ! grep -q '^/swapfile ' /etc/fstab 2>/dev/null; then
        echo '/swapfile none swap sw 0 0' >> /etc/fstab
      fi
    else
      echo "==> [警告] swapon /swapfile 失败，已跳过写入 /etc/fstab" >&2
    fi
  fi
elif [[ "$MEM_TOTAL_MB" -gt 0 && "$MEM_TOTAL_MB" -le 2200 && "$SWAP_TOTAL_MB" -lt 256 ]]; then
  echo "==> [提示] 当前云主机内存仅 ${MEM_TOTAL_MB} MB 且未开启 Swap；如需防多进程峰值内存溢出，可追加 --swap 2048"
fi

if [[ -z "$TARGET_TAG" ]]; then
  API_URL="https://api.github.com/repos/${REPO}/releases/latest"
else
  TAG_NORM="v${TARGET_TAG#v}"
  API_URL="https://api.github.com/repos/${REPO}/releases/tags/${TAG_NORM}"
fi

echo "==> 正在查询发布版本信息 (${REPO})..."
RELEASE_JSON="$(curl -fsSL -H "Accept: application/vnd.github+json" "$API_URL")"
PARSED_INFO="$(printf '%s' "$RELEASE_JSON" | TARGET="$TARGET" python3 -c '
import json, os, sys
rel = json.load(sys.stdin)
tag = str(rel.get("tag_name") or "").strip()
ver = tag.lstrip("vV")
target = os.environ["TARGET"]
expected = f"telegram-checkin-v{ver}-{target}.tar.gz"
assets = {str(a.get("name") or ""): str(a.get("browser_download_url") or "") for a in (rel.get("assets") or [])}
pkg_url = assets.get(expected, "")
sha_url = assets.get(expected + ".sha256", "")
if not pkg_url or not sha_url:
    raise SystemExit(f"Release {tag} 缺少 {expected} 或 .sha256")
print(ver)
print(expected)
print(pkg_url)
print(sha_url)
')"

VERSION="$(printf '%s\n' "$PARSED_INFO" | sed -n '1p')"
PKG_NAME="$(printf '%s\n' "$PARSED_INFO" | sed -n '2p')"
PKG_URL="$(printf '%s\n' "$PARSED_INFO" | sed -n '3p')"
SHA_URL="$(printf '%s\n' "$PARSED_INFO" | sed -n '4p')"

TMP_DIR="$(mktemp -d /tmp/tg-checkin-install.XXXXXX)"
TMP_BUNDLE=""
cleanup_install() {
  if [[ -n "${TMP_BUNDLE:-}" && -f "$TMP_BUNDLE" ]]; then
    rm -f "$TMP_BUNDLE"
  fi
  rm -rf "$TMP_DIR"
}
trap cleanup_install EXIT

echo "==> 正在下载 ${PKG_NAME}..."
curl -fL --retry 3 -o "${TMP_DIR}/${PKG_NAME}" "$PKG_URL"
curl -fL --retry 3 -o "${TMP_DIR}/${PKG_NAME}.sha256" "$SHA_URL"

echo "==> 正在校验 SHA-256 完整性..."
(cd "$TMP_DIR" && sha256sum -c "${PKG_NAME}.sha256")

echo "==> 正在创建服务账号与数据目录..."
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi

mkdir -p "$INSTALL_DIR" "$DATA_DIR"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "$DATA_DIR"
chmod 700 "$DATA_DIR"

EXTRACT_DIR="${TMP_DIR}/extract"
mkdir -p "$EXTRACT_DIR"
tar -xzf "${TMP_DIR}/${PKG_NAME}" -C "$EXTRACT_DIR"
INNER_DIR="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [[ -z "$INNER_DIR" || ! -f "${INNER_DIR}/telegram-checkin" ]]; then
  echo "解压包结构异常，未找到可执行文件 telegram-checkin" >&2
  exit 1
fi

if systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null; then
  echo "==> 检测到正在运行的旧服务，先平滑停止..."
  systemctl stop "$SERVICE_NAME"
fi

echo "==> 正在安装程序文件到 ${INSTALL_DIR}..."
rm -rf "${INSTALL_DIR}.new"
mv "$INNER_DIR" "${INSTALL_DIR}.new"
chmod +x "${INSTALL_DIR}.new/telegram-checkin"
HAS_BAK=0
if [[ -d "$INSTALL_DIR" ]]; then
  rm -rf "${INSTALL_DIR}.bak"
  mv "$INSTALL_DIR" "${INSTALL_DIR}.bak"
  HAS_BAK=1
fi
if ! mv "${INSTALL_DIR}.new" "$INSTALL_DIR"; then
  echo "==> [错误] 切换新版本目录失败，正在回滚原目录..." >&2
  if [[ $HAS_BAK -eq 1 && -d "${INSTALL_DIR}.bak" ]]; then
    mv "${INSTALL_DIR}.bak" "$INSTALL_DIR" || true
  fi
  rm -rf "${INSTALL_DIR}.new" || true
  exit 1
fi
rm -rf "${INSTALL_DIR}.bak"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "$INSTALL_DIR"
chmod 755 "$INSTALL_DIR" "${INSTALL_DIR}/telegram-checkin"

echo "==> 正在安装 Chromium 系统依赖..."
if ! "${INSTALL_DIR}/telegram-checkin" --install-browser-deps; then
  echo "==> [警告] 自动安装浏览器系统依赖未完成（非 Debian/Ubuntu 发行版请手动安装 Chromium 依赖）" >&2
fi

if [[ "$FULL_BROWSER" -eq 1 ]]; then
  echo "==> 正在为服务账号安装完整单内核 Chromium 浏览器 (--no-shell)..."
  runuser -u "$SERVICE_USER" -- "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --install-browser --no-shell
else
  echo "==> 正在为服务账号安装轻量无头 Chromium 内核 (--only-shell，立省约 200 MB)..."
  runuser -u "$SERVICE_USER" -- "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --install-browser --only-shell
fi

if [[ -n "$BUNDLE_PATH" ]]; then
  echo "==> 正在校验并导入跨平台迁移数据包..."
  TMP_BUNDLE="${DATA_DIR}/.import-bundle.zip"
  cp "$BUNDLE_PATH" "$TMP_BUNDLE"
  chown "${SERVICE_USER}:${SERVICE_USER}" "$TMP_BUNDLE"
  chmod 600 "$TMP_BUNDLE"
  runuser -u "$SERVICE_USER" -- "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --import-data "$TMP_BUNDLE"
  rm -f "$TMP_BUNDLE"
  TMP_BUNDLE=""
else
  runuser -u "$SERVICE_USER" -- "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --adapt-cloud >/dev/null 2>&1 || true
fi

NEED_TOKEN="$WITH_TOKEN"
case "$GUI_HOST" in
  127.0.0.1|localhost|::1) ;;
  *) NEED_TOKEN=1 ;;
esac

if [[ ! -f "$ENV_FILE" ]]; then
  if [[ $NEED_TOKEN -eq 1 ]]; then
    GEN_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
    TOKEN_LINE="CHECKIN_GUI_TOKEN=${GEN_TOKEN}"
  else
    TOKEN_LINE="# CHECKIN_GUI_TOKEN="
  fi
  cat > "$ENV_FILE" <<EOF
CHECKIN_GUI_HOST=${GUI_HOST}
CHECKIN_GUI_PORT=${GUI_PORT}
CHECKIN_HOME=${DATA_DIR}
PLAYWRIGHT_BROWSERS_PATH=${DATA_DIR}/data/browsers
${TOKEN_LINE}
# 可选：通过环境变量配置 Server酱 SendKey
# SERVERCHAN_SENDKEY=
EOF
  chmod 600 "$ENV_FILE"
  chown root:root "$ENV_FILE"
  CREATED_ENV=1
else
  CREATED_ENV=0
  ENV_HOST="$(grep '^CHECKIN_GUI_HOST=' "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d "\"' \r" || true)"
  ENV_PORT="$(grep '^CHECKIN_GUI_PORT=' "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d "\"' \r" || true)"
  if [[ -n "$ENV_HOST" ]]; then GUI_HOST="$ENV_HOST"; fi
  if [[ "$ENV_PORT" =~ ^[0-9]+$ ]]; then GUI_PORT="$ENV_PORT"; fi
fi

echo "==> 正在执行环境、无头浏览器与 Telegram 网络连通性自检 (--doctor --browser --network)..."
if ! runuser -u "$SERVICE_USER" -- "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --doctor --browser --network; then
  echo "==> [警告] 网络或环境自检存在未通过项（若服务器需代理访问 Telegram，启动后可在网页控制台设置 web_proxy）"
  runuser -u "$SERVICE_USER" -- "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --doctor --browser
fi

UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Telegram check-in dashboard and daily scheduler
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONUTF8=1
Environment=CHECKIN_NO_BROWSER=1
Environment=CHECKIN_HOME=${DATA_DIR}
Environment=PLAYWRIGHT_BROWSERS_PATH=${DATA_DIR}/data/browsers
EnvironmentFile=-${ENV_FILE}
ExecStart=${INSTALL_DIR}/telegram-checkin --gui
Restart=always
RestartSec=3
TimeoutStopSec=90
KillSignal=SIGINT
OOMScoreAdjust=-200
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME"
TOKEN_VAL="$(grep '^CHECKIN_GUI_TOKEN=' "$ENV_FILE" 2>/dev/null | cut -d= -f2- || true)"
HEALTH_MSG="未自动启动 (--no-start)"
if [[ $AUTO_START -eq 1 ]]; then
  systemctl restart "$SERVICE_NAME"
  PROBE_ADDR="127.0.0.1"
  if [[ "$GUI_HOST" == "::1" ]]; then PROBE_ADDR="[::1]"; fi
  HEALTH_MSG="等待服务端口响应超时，请用 journalctl 查看日志"
  for _ in $(seq 1 20); do
    if STATUS_JSON="$(curl -fsS -m 2 ${TOKEN_VAL:+-H "X-Token: ${TOKEN_VAL}"} "http://${PROBE_ADDR}:${GUI_PORT}/api/status" 2>/dev/null)"; then
      HEALTH_MSG="$(printf '%s' "$STATUS_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
accs = d.get("accounts") or []
logged = sum(1 for a in accs if a.get("status") == "上次已登录")
sch = (d.get("automation") or {}).get("settings") or {}
sch_txt = f"每日 {sch.get(\"time\")} ({sch.get(\"timezone\")})" if sch.get("enabled") else "未启用"
print(f"HTTP 握手成功 · 账号 {logged}/{len(accs)} 已就绪 · 定时计划: {sch_txt}")
' 2>/dev/null || echo "HTTP 握手成功")"
      break
    fi
    sleep 0.5
  done
fi

echo ""
echo "=========================================================="
echo "Telegram Checkin v${VERSION} (${TARGET}) 部署完成！"
echo "程序目录: ${INSTALL_DIR}"
echo "数据目录: ${DATA_DIR}"
echo "环境变量: ${ENV_FILE}"
echo "系统服务: ${SERVICE_NAME}.service"
echo "服务自检: ${HEALTH_MSG}"
echo "监听地址: http://${GUI_HOST}:${GUI_PORT}"
if [[ -n "$TOKEN_VAL" ]]; then
  if [[ $CREATED_ENV -eq 1 ]]; then
    echo "控制台初始访问令牌: ${TOKEN_VAL}"
  else
    echo "控制台已配置访问令牌（详见 ${ENV_FILE}）"
  fi
fi
case "$GUI_HOST" in
  127.0.0.1|localhost|::1)
    echo "访问方式: 请在本机执行 SSH 隧道后打开 http://127.0.0.1:${GUI_PORT}"
    echo "  ssh -L ${GUI_PORT}:127.0.0.1:${GUI_PORT} <用户>@<服务器IP>"
    ;;
  *)
    echo "访问方式: 已监听非回环地址，请配合 HTTPS 反向代理及访问令牌使用"
    ;;
esac
echo "管理命令:"
echo "  查看状态: sudo systemctl status ${SERVICE_NAME}"
echo "  快速巡检: sudo -u ${SERVICE_USER} ${INSTALL_DIR}/telegram-checkin --home ${DATA_DIR} --status"
echo "  查看日志: sudo journalctl -u ${SERVICE_NAME} -f"
echo "  导入迁移: sudo -u ${SERVICE_USER} ${INSTALL_DIR}/telegram-checkin --home ${DATA_DIR} --import-data /path/to/cloud-migration-bundle.zip"
echo "=========================================================="
