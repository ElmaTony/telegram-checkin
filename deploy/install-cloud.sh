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
PROXY_URL=""
PLAYWRIGHT_HOST=""
AUTO_START=1
WITH_TOKEN=0
FULL_BROWSER=0
SWAP_MB=0
HOST_SET=0
PORT_SET=0
HOME_SET=0
TOKEN_SET=0

usage() {
  cat <<'EOF'
用法: sudo bash install-cloud.sh [选项]

选项:
  --bundle <zip路径>      安装后立即导入从本机导出的 cloud-migration-bundle.zip
  --port <端口>           控制台监听端口（默认: 8577）
  --host <地址>           控制台监听地址（默认: 127.0.0.1；设置非回环地址时自动生成访问令牌）
  --public                便捷开启公网/局域网监听（等价于 --host 0.0.0.0，并自动生成访问令牌）
  --with-token            即使监听 127.0.0.1 也生成控制台访问令牌 CHECKIN_GUI_TOKEN
  --proxy <URL>           下载与部署阶段使用的代理地址（如 http://127.0.0.1:7890）
  --playwright-host <URL> 自定义 Playwright 浏览器下载镜像源
  --full-browser          下载完整版桌面 Chromium（默认仅装轻量无头内核 --only-shell，立省约 200 MB）
  --swap <MB>             当主机未启用 Swap 时自动创建指定 MB 的 /swapfile（如 --swap 2048 防低配主机 OOM）
  --install-dir <目录>    程序安装目录（默认: /opt/telegram-checkin）
  --home <目录>           配置、会话、历史数据目录（默认: /var/lib/telegram-checkin）
  --user <用户名>         运行服务的系统用户（默认: telegram-checkin）
  --version <标签>        指定版本如 v1.6.8（默认拉取最新正式版）
  --repo <owner/repo>     指定 GitHub 仓库（默认官方发行仓库）
  --no-start              仅安装配置，暂不启动 systemd 服务
  -h, --help              显示此帮助信息
EOF
}

need_arg() {
  if [[ $# -lt 2 || -z "${2:-}" ]]; then
    echo "选项 $1 缺少参数值" >&2
    usage >&2
    exit 1
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle) need_arg "$@"; BUNDLE_PATH="${2}"; shift 2 ;;
    --port) need_arg "$@"; GUI_PORT="${2}"; PORT_SET=1; shift 2 ;;
    --host) need_arg "$@"; GUI_HOST="${2}"; HOST_SET=1; shift 2 ;;
    --public) GUI_HOST="0.0.0.0"; WITH_TOKEN=1; HOST_SET=1; TOKEN_SET=1; shift ;;
    --with-token) WITH_TOKEN=1; TOKEN_SET=1; shift ;;
    --proxy) need_arg "$@"; PROXY_URL="${2}"; shift 2 ;;
    --playwright-host) need_arg "$@"; PLAYWRIGHT_HOST="${2}"; shift 2 ;;
    --full-browser) FULL_BROWSER=1; shift ;;
    --swap) need_arg "$@"; SWAP_MB="${2}"; shift 2 ;;
    --install-dir) need_arg "$@"; INSTALL_DIR="${2}"; shift 2 ;;
    --home) need_arg "$@"; DATA_DIR="${2}"; HOME_SET=1; shift 2 ;;
    --user) need_arg "$@"; SERVICE_USER="${2}"; shift 2 ;;
    --version) need_arg "$@"; TARGET_TAG="${2}"; shift 2 ;;
    --repo) need_arg "$@"; REPO="${2}"; shift 2 ;;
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

read_env_field() {
  local key="$1"
  local file="$2"
  [[ -f "$file" ]] || return 0
  python3 - "$file" "$key" <<'PY' 2>/dev/null || true
import sys
from pathlib import Path
p = Path(sys.argv[1])
key = sys.argv[2] + '='
val = ''
for raw in p.read_text(encoding='utf-8', errors='replace').splitlines():
    line = raw.rstrip('\r')
    if line.startswith(key):
        v = line[len(key):].strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
            v = v[1:-1]
        val = v
if val:
    print(val)
PY
}

if [[ $HOME_SET -eq 0 && -f "$ENV_FILE" ]]; then
  EXISTING_HOME="$(read_env_field "CHECKIN_HOME" "$ENV_FILE")"
  if [[ -n "$EXISTING_HOME" && "$EXISTING_HOME" != "/" ]]; then
    DATA_DIR="${EXISTING_HOME%/}"
  fi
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

CURL_COMMON=(-fL --retry 3 --retry-delay 2 --connect-timeout 15)
if [[ -n "$PROXY_URL" ]]; then
  CURL_COMMON+=(-x "$PROXY_URL")
  export HTTP_PROXY="$PROXY_URL" HTTPS_PROXY="$PROXY_URL"
fi
if [[ -n "$PLAYWRIGHT_HOST" ]]; then
  export PLAYWRIGHT_DOWNLOAD_HOST="$PLAYWRIGHT_HOST"
fi
GH_AUTH_TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
CURL_GH_CFG=""
cleanup_gh_cfg() {
  if [[ -n "${CURL_GH_CFG:-}" && -f "$CURL_GH_CFG" ]]; then
    rm -f "$CURL_GH_CFG"
  fi
}
trap cleanup_gh_cfg EXIT
API_HEADERS=(-H "Accept: application/vnd.github+json")
if [[ -n "$GH_AUTH_TOKEN" ]]; then
  CURL_GH_CFG="$(mktemp /tmp/tg-gh-hdr.XXXXXX)"
  chmod 600 "$CURL_GH_CFG"
  printf 'header = "Authorization: Bearer %s"\n' "$GH_AUTH_TOKEN" > "$CURL_GH_CFG"
  API_HEADERS+=(-K "$CURL_GH_CFG")
fi

# 低配云主机内存与 Swap 检测 / 自动初始化
MEM_TOTAL_MB="$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)"
SWAP_TOTAL_MB="$(awk '/^SwapTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)"
if [[ "$SWAP_MB" =~ ^[0-9]+$ ]] && [[ "$SWAP_MB" -ge 256 ]] && [[ "$SWAP_TOTAL_MB" -lt 256 ]]; then
  if [[ ! -f /swapfile ]]; then
    echo "==> 检测到主机内存 ${MEM_TOTAL_MB} MB 且无活跃 Swap，正在创建 ${SWAP_MB} MB /swapfile..."
    SWAP_READY=0
    if fallocate -l "${SWAP_MB}M" /swapfile 2>/dev/null; then
      chmod 600 /swapfile
      if mkswap /swapfile >/dev/null 2>&1 && swapon /swapfile 2>/dev/null; then
        SWAP_READY=1
      fi
    fi
    if [[ $SWAP_READY -eq 0 ]]; then
      rm -f /swapfile
      if dd if=/dev/zero of=/swapfile bs=1M count="$SWAP_MB" status=none 2>/dev/null; then
        chmod 600 /swapfile
        if mkswap /swapfile >/dev/null 2>&1 && swapon /swapfile 2>/dev/null; then
          SWAP_READY=1
        fi
      fi
    fi
    if [[ $SWAP_READY -eq 1 ]]; then
      if ! grep -q '^/swapfile ' /etc/fstab 2>/dev/null; then
        echo '/swapfile none swap sw 0 0' >> /etc/fstab
      fi
    else
      rm -f /swapfile
      echo "==> [警告] 自动创建并启用 /swapfile 失败，已清理临时文件" >&2
    fi
  elif ! grep -q '^/swapfile ' /proc/swaps 2>/dev/null; then
    swapon /swapfile 2>/dev/null || echo "==> [警告] /swapfile 已存在但激活失败，请手动核对权限" >&2
  fi
elif [[ "$MEM_TOTAL_MB" -gt 0 && "$MEM_TOTAL_MB" -le 2200 && "$SWAP_TOTAL_MB" -lt 256 ]]; then
  echo "==> [提示] 当前云主机内存仅 ${MEM_TOTAL_MB} MB 且未开启 Swap；如需防多进程峰值内存溢出，可追加 --swap 2048"
fi

if [[ -z "$TARGET_TAG" ]]; then
  API_URL="https://api.github.com/repos/${REPO}/releases/latest"
else
  TAG_CLEAN_IN="${TARGET_TAG#v}"
  TAG_CLEAN_IN="${TAG_CLEAN_IN#V}"
  TAG_NORM="v${TAG_CLEAN_IN}"
  API_URL="https://api.github.com/repos/${REPO}/releases/tags/${TAG_NORM}"
fi

echo "==> 正在查询发布版本信息 (${REPO})..."
PARSED_INFO=""
if RELEASE_JSON="$(curl "${CURL_COMMON[@]}" -s "${API_HEADERS[@]}" "$API_URL" 2>/dev/null)"; then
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
' 2>/dev/null || true)"
fi

if [[ -z "$PARSED_INFO" ]]; then
  if [[ -n "$TARGET_TAG" ]]; then
    TAG_CLEAN_FB="${TARGET_TAG#v}"
    TAG_CLEAN_FB="${TAG_CLEAN_FB#V}"
    TAG_FALLBACK="v${TAG_CLEAN_FB}"
  else
    REDIRECT_URL="$(curl -sI --connect-timeout 15 ${PROXY_URL:+-x "$PROXY_URL"} -o /dev/null -w '%{redirect_url}' "https://github.com/${REPO}/releases/latest" || true)"
    TAG_FALLBACK="${REDIRECT_URL##*/}"
  fi
  if [[ "$TAG_FALLBACK" =~ ^[vV]?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    VER_FALLBACK="${TAG_FALLBACK#v}"
    VER_FALLBACK="${VER_FALLBACK#V}"
    TAG_CLEAN="v${VER_FALLBACK}"
    PKG_FALLBACK="telegram-checkin-v${VER_FALLBACK}-${TARGET}.tar.gz"
    PKG_URL_FALLBACK="https://github.com/${REPO}/releases/download/${TAG_CLEAN}/${PKG_FALLBACK}"
    PARSED_INFO="$(printf '%s\n%s\n%s\n%s\n' "$VER_FALLBACK" "$PKG_FALLBACK" "$PKG_URL_FALLBACK" "${PKG_URL_FALLBACK}.sha256")"
  else
    echo "无法从 GitHub 获取发行版本信息（可能触发 API 限流），请检查网络、配置 --proxy 或设置 GITHUB_TOKEN" >&2
    exit 1
  fi
fi

VERSION="$(printf '%s\n' "$PARSED_INFO" | sed -n '1p')"
PKG_NAME="$(printf '%s\n' "$PARSED_INFO" | sed -n '2p')"
PKG_URL="$(printf '%s\n' "$PARSED_INFO" | sed -n '3p')"
SHA_URL="$(printf '%s\n' "$PARSED_INFO" | sed -n '4p')"

TMP_DIR="$(mktemp -d /tmp/tg-checkin-install.XXXXXX)"
TMP_BUNDLE=""
WAS_ACTIVE=0
ROLLED_BAK=0
ENV_BAK=""
UNIT_BAK=""
UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
rollback_on_error() {
  local rc=$?
  if [[ $rc -ne 0 ]]; then
    rm -rf "${INSTALL_DIR}.new" 2>/dev/null || true
    if [[ -n "${ENV_BAK:-}" && -f "$ENV_BAK" ]]; then
      cp -p "$ENV_BAK" "$ENV_FILE" 2>/dev/null || true
    fi
    if [[ -n "${UNIT_BAK:-}" && -f "$UNIT_BAK" ]]; then
      cp -p "$UNIT_BAK" "$UNIT_FILE" 2>/dev/null || true
      systemctl daemon-reload 2>/dev/null || true
    fi
    if [[ $ROLLED_BAK -eq 1 && -d "${INSTALL_DIR}.bak" ]]; then
      echo "==> [错误] 部署中断或服务自检未通过，正在回滚原有程序目录..." >&2
      rm -rf "${INSTALL_DIR}.failed" 2>/dev/null || true
      if [[ -d "$INSTALL_DIR" ]]; then
        mv "$INSTALL_DIR" "${INSTALL_DIR}.failed" || true
      fi
      if mv "${INSTALL_DIR}.bak" "$INSTALL_DIR"; then
        rm -rf "${INSTALL_DIR}.failed" 2>/dev/null || true
        if [[ $WAS_ACTIVE -eq 1 ]]; then
          systemctl start "$SERVICE_NAME" 2>/dev/null || true
        fi
      fi
    elif [[ $WAS_ACTIVE -eq 1 && -x "${INSTALL_DIR}/telegram-checkin" ]]; then
      systemctl start "$SERVICE_NAME" 2>/dev/null || true
    fi
  fi
  if [[ -n "${TMP_BUNDLE:-}" && -f "$TMP_BUNDLE" ]]; then
    rm -f "$TMP_BUNDLE"
  fi
  cleanup_gh_cfg
  if [[ -n "${CURL_TOKEN_CFG:-}" && -f "$CURL_TOKEN_CFG" ]]; then
    rm -f "$CURL_TOKEN_CFG"
  fi
  rm -rf "$TMP_DIR"
  exit $rc
}
trap rollback_on_error EXIT

echo "==> 正在下载 ${PKG_NAME}..."
curl "${CURL_COMMON[@]}" -o "${TMP_DIR}/${PKG_NAME}" "$PKG_URL"
curl "${CURL_COMMON[@]}" -o "${TMP_DIR}/${PKG_NAME}.sha256" "$SHA_URL"

echo "==> 正在校验 SHA-256 完整性..."
(cd "$TMP_DIR" && sha256sum -c "${PKG_NAME}.sha256")

echo "==> 正在创建服务账号与数据目录..."
NOLOGIN_BIN="$(command -v nologin || echo /bin/false)"
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --user-group --shell "$NOLOGIN_BIN" "$SERVICE_USER"
fi
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"

mkdir -p "$INSTALL_DIR" "$DATA_DIR"
chown -R "${SERVICE_USER}:${SERVICE_GROUP}" "$DATA_DIR"
chmod 700 "$DATA_DIR"

EXTRACT_DIR="${TMP_DIR}/extract"
mkdir -p "$EXTRACT_DIR"
tar -xzf "${TMP_DIR}/${PKG_NAME}" -C "$EXTRACT_DIR"
INNER_DIR=""
for cand in "${EXTRACT_DIR}"/*; do
  if [[ -d "$cand" && -f "${cand}/telegram-checkin" ]]; then
    INNER_DIR="$cand"
    break
  fi
done
if [[ -z "$INNER_DIR" || ! -f "${INNER_DIR}/telegram-checkin" ]]; then
  echo "解压包结构异常，未找到可执行文件 telegram-checkin" >&2
  exit 1
fi

if systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null; then
  WAS_ACTIVE=1
  echo "==> 检测到正在运行的旧服务，先平滑停止..."
  systemctl stop "$SERVICE_NAME"
fi

echo "==> 正在安装程序文件到 ${INSTALL_DIR}..."
rm -rf "${INSTALL_DIR}.new"
mv "$INNER_DIR" "${INSTALL_DIR}.new"
chmod +x "${INSTALL_DIR}.new/telegram-checkin"
if [[ -f "${INSTALL_DIR}/telegram-checkin" ]]; then
  rm -rf "${INSTALL_DIR}.bak"
  mv "$INSTALL_DIR" "${INSTALL_DIR}.bak"
  ROLLED_BAK=1
elif [[ -d "$INSTALL_DIR" ]]; then
  rm -rf "$INSTALL_DIR"
fi
mv "${INSTALL_DIR}.new" "$INSTALL_DIR"
if [[ "$SERVICE_GROUP" == "$SERVICE_USER" ]]; then
  chown -R "${SERVICE_USER}:${SERVICE_USER}" "$INSTALL_DIR"
else
  chown -R "${SERVICE_USER}:${SERVICE_GROUP}" "$INSTALL_DIR"
fi
chmod 755 "$INSTALL_DIR" "${INSTALL_DIR}/telegram-checkin"

echo "==> 正在安装 Chromium 系统依赖..."
if ! "${INSTALL_DIR}/telegram-checkin" --install-browser-deps; then
  echo "==> [警告] 自动安装浏览器系统依赖未完成（非 Debian/Ubuntu 发行版请手动安装 Chromium 依赖）" >&2
fi

RUN_ENV=(
  "CHECKIN_HOME=${DATA_DIR}"
  "PLAYWRIGHT_BROWSERS_PATH=${DATA_DIR}/data/browsers"
)
if [[ -n "$PROXY_URL" ]]; then
  RUN_ENV+=("HTTP_PROXY=${PROXY_URL}" "HTTPS_PROXY=${PROXY_URL}")
fi
if [[ -n "$PLAYWRIGHT_HOST" ]]; then
  RUN_ENV+=("PLAYWRIGHT_DOWNLOAD_HOST=${PLAYWRIGHT_HOST}")
fi

if [[ "$FULL_BROWSER" -eq 1 ]]; then
  echo "==> 正在为服务账号安装完整单内核 Chromium 浏览器 (--no-shell --if-missing)..."
  runuser -u "$SERVICE_USER" -- env "${RUN_ENV[@]}" "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --install-browser --no-shell --if-missing
else
  echo "==> 正在为服务账号安装轻量无头 Chromium 内核 (--only-shell --if-missing，立省约 200 MB)..."
  runuser -u "$SERVICE_USER" -- env "${RUN_ENV[@]}" DISPLAY="" WAYLAND_DISPLAY="" "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --install-browser --only-shell --if-missing
fi

ADAPT_FLAGS=()
if [[ "$FULL_BROWSER" -eq 0 ]]; then
  ADAPT_FLAGS+=(--headless)
fi
if [[ -n "$BUNDLE_PATH" ]]; then
  echo "==> 正在校验并导入跨平台迁移数据包..."
  IMPORT_TARGET="${DATA_DIR}/.import-bundle.zip"
  SAME_BUNDLE="$(python3 - "$BUNDLE_PATH" "$IMPORT_TARGET" <<'PY' 2>/dev/null || echo 0
import os, sys
try:
    print(1 if os.path.exists(sys.argv[2]) and os.path.samefile(sys.argv[1], sys.argv[2]) else 0)
except OSError:
    print(0)
PY
)"
  if [[ "$SAME_BUNDLE" != "1" ]]; then
    TMP_BUNDLE="$IMPORT_TARGET"
    cp "$BUNDLE_PATH" "$TMP_BUNDLE"
  fi
  chown "${SERVICE_USER}:${SERVICE_GROUP}" "$IMPORT_TARGET"
  chmod 600 "$IMPORT_TARGET"
  runuser -u "$SERVICE_USER" -- env "${RUN_ENV[@]}" DISPLAY="" WAYLAND_DISPLAY="" "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --import-data "$IMPORT_TARGET" "${ADAPT_FLAGS[@]}"
  if [[ -n "$TMP_BUNDLE" ]]; then
    rm -f "$TMP_BUNDLE"
    TMP_BUNDLE=""
  fi
else
  runuser -u "$SERVICE_USER" -- env "${RUN_ENV[@]}" DISPLAY="" WAYLAND_DISPLAY="" "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --adapt-cloud "${ADAPT_FLAGS[@]}" >/dev/null 2>&1 || true
fi

read_cfg_gui_field() {
  local field="$1"
  local cfg_file="${DATA_DIR}/config.yaml"
  [[ -f "$cfg_file" ]] || return 0
  python3 - "$cfg_file" "$field" <<'PY' 2>/dev/null || true
import sys
from pathlib import Path
p = Path(sys.argv[1])
key = sys.argv[2]
try:
    import yaml
    d = yaml.safe_load(p.read_text(encoding='utf-8')) or {}
    if isinstance(d, dict) and d.get(key) is not None:
        print(str(d.get(key)).strip())
    sys.exit(0)
except ImportError:
    pass
except Exception:
    sys.exit(0)
try:
    prefix = key + ':'
    for raw in p.read_text(encoding='utf-8').splitlines():
        if not raw or raw[0].isspace() or raw.lstrip().startswith('#'):
            continue
        if raw.startswith(prefix):
            val = raw.split(':', 1)[1].strip()
            if val and val[0] in ('"', "'"):
                q = val[0]
                end = val.find(q, 1)
                val = val[1:end] if end != -1 else val[1:]
            else:
                val = val.split(' #', 1)[0].strip()
            print(val)
            break
except Exception:
    pass
PY
}

read_cfg_gui_token() {
  read_cfg_gui_field "gui_token"
}

GUI_HOST_CLEAN="${GUI_HOST#[}"
GUI_HOST_CLEAN="${GUI_HOST_CLEAN%]}"
NEED_TOKEN="$WITH_TOKEN"
EXISTING_CFG_TOKEN="$(read_cfg_gui_token)"
if [[ -f "$ENV_FILE" ]]; then
  ENV_BAK="${TMP_DIR}/env.bak"
  cp -p "$ENV_FILE" "$ENV_BAK" 2>/dev/null || true
fi
if [[ ! -f "$ENV_FILE" ]]; then
  case "$GUI_HOST_CLEAN" in
    127.0.0.1|localhost|::1) ;;
    *) NEED_TOKEN=1 ;;
  esac
  if [[ $NEED_TOKEN -eq 1 ]]; then
    if [[ -n "$EXISTING_CFG_TOKEN" ]]; then
      TOKEN_LINE="# CHECKIN_GUI_TOKEN="
    else
      GEN_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
      TOKEN_LINE="CHECKIN_GUI_TOKEN=${GEN_TOKEN}"
    fi
  else
    TOKEN_LINE="# CHECKIN_GUI_TOKEN="
  fi
  cat > "$ENV_FILE" <<EOF
CHECKIN_GUI_HOST=${GUI_HOST_CLEAN}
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
  ENV_HOST="$(read_env_field "CHECKIN_GUI_HOST" "$ENV_FILE")"
  ENV_PORT="$(read_env_field "CHECKIN_GUI_PORT" "$ENV_FILE")"
  if [[ $HOST_SET -eq 0 ]]; then
    if [[ -n "$ENV_HOST" ]]; then
      GUI_HOST="$ENV_HOST"
    else
      CFG_HOST="$(read_cfg_gui_field "gui_host")"
      if [[ -n "$CFG_HOST" ]]; then
        GUI_HOST="$CFG_HOST"
      fi
    fi
  fi
  GUI_HOST_CLEAN="${GUI_HOST#[}"
  GUI_HOST_CLEAN="${GUI_HOST_CLEAN%]}"
  if [[ $PORT_SET -eq 0 ]]; then
    if [[ "$ENV_PORT" =~ ^[0-9]+$ ]]; then
      GUI_PORT="$ENV_PORT"
    else
      CFG_PORT="$(read_cfg_gui_field "gui_port")"
      if [[ "$CFG_PORT" =~ ^[0-9]+$ ]]; then
        GUI_PORT="$CFG_PORT"
      fi
    fi
  fi
  case "$GUI_HOST_CLEAN" in
    127.0.0.1|localhost|::1) ;;
    *) NEED_TOKEN=1 ;;
  esac
  EXISTING_ENV_TOKEN="$(read_env_field "CHECKIN_GUI_TOKEN" "$ENV_FILE")"
  GEN_EXTRA_TOKEN=""
  if [[ $NEED_TOKEN -eq 1 && -z "$EXISTING_ENV_TOKEN" && -z "$EXISTING_CFG_TOKEN" ]]; then
    GEN_EXTRA_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
    CREATED_ENV=1
  fi
  python3 - "$ENV_FILE" "$HOST_SET" "$GUI_HOST_CLEAN" "$PORT_SET" "$GUI_PORT" "$HOME_SET" "$DATA_DIR" "$GEN_EXTRA_TOKEN" <<'PY'
import os, sys, tempfile
from pathlib import Path
env_p = Path(sys.argv[1])
host_set, host_v, port_set, port_v, home_set, home_v, new_tok = sys.argv[2:]
lines = env_p.read_text(encoding='utf-8').splitlines()
updates = {}
if home_set == '1' or not any(line.strip().startswith('PLAYWRIGHT_BROWSERS_PATH=') for line in lines):
    updates['PLAYWRIGHT_BROWSERS_PATH'] = f'{home_v}/data/browsers'
if host_set == '1':
    updates['CHECKIN_GUI_HOST'] = host_v
if port_set == '1':
    updates['CHECKIN_GUI_PORT'] = port_v
if home_set == '1':
    updates['CHECKIN_HOME'] = home_v
if new_tok:
    updates['CHECKIN_GUI_TOKEN'] = new_tok
out, seen = [], set()
for line in lines:
    stripped = line.strip()
    matched = None
    for k in updates:
        if stripped.startswith(k + '=') or (k == 'CHECKIN_GUI_TOKEN' and stripped.startswith('# CHECKIN_GUI_TOKEN=')):
            matched = k
            break
    if matched:
        if matched not in seen:
            out.append(f'{matched}={updates[matched]}')
            seen.add(matched)
    else:
        out.append(line)
for k, v in updates.items():
    if k not in seen:
        out.append(f'{k}={v}')
fd, tmp_name = tempfile.mkstemp(prefix='.env.tmp.', dir=str(env_p.parent))
try:
    os.write(fd, ('\n'.join(out) + '\n').encode('utf-8'))
    os.close(fd)
    os.chmod(tmp_name, 0o600)
    os.replace(tmp_name, env_p)
except BaseException:
    try: os.close(fd)
    except OSError: pass
    try: os.unlink(tmp_name)
    except OSError: pass
    raise
PY
fi

echo "==> 正在执行环境、无头浏览器与 Telegram 网络连通性自检 (--doctor --browser --network)..."
if ! runuser -u "$SERVICE_USER" -- env "${RUN_ENV[@]}" "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --doctor --browser --network; then
  echo "==> [警告] 网络或环境自检存在未通过项（若服务器需代理访问 Telegram，启动后可在网页控制台设置 web_proxy）"
  runuser -u "$SERVICE_USER" -- env "${RUN_ENV[@]}" "${INSTALL_DIR}/telegram-checkin" --home "$DATA_DIR" --doctor --browser
fi

if [[ -f "$UNIT_FILE" ]]; then
  UNIT_BAK="${TMP_DIR}/unit.bak"
  cp -p "$UNIT_FILE" "$UNIT_BAK" 2>/dev/null || true
fi
cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Telegram check-in dashboard and daily scheduler
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_GROUP}
WorkingDirectory=${INSTALL_DIR}
Environment="PYTHONUNBUFFERED=1"
Environment="PYTHONUTF8=1"
Environment="CHECKIN_NO_BROWSER=1"
Environment="CHECKIN_MANAGED_BY=systemd"
Environment="CHECKIN_HOME=${DATA_DIR}"
Environment="PLAYWRIGHT_BROWSERS_PATH=${DATA_DIR}/data/browsers"
EnvironmentFile=-${ENV_FILE}
ExecStart="${INSTALL_DIR}/telegram-checkin" --gui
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
TOKEN_VAL="$(read_env_field "CHECKIN_GUI_TOKEN" "$ENV_FILE")"
if [[ -z "$TOKEN_VAL" ]]; then
  TOKEN_VAL="$(read_cfg_gui_token)"
fi
HEALTH_MSG="未自动启动 (--no-start)"
if [[ $AUTO_START -eq 1 ]]; then
  systemctl restart "$SERVICE_NAME"
  case "$GUI_HOST_CLEAN" in
    0.0.0.0|127.0.0.1|localhost|"") PROBE_ADDR="127.0.0.1" ;;
    ::|::1|::0) PROBE_ADDR="[::1]" ;;
    *:*) PROBE_ADDR="[${GUI_HOST_CLEAN}]" ;;
    *) PROBE_ADDR="$GUI_HOST_CLEAN" ;;
  esac
  CURL_AUTH=()
  CURL_TOKEN_CFG=""
  if [[ -n "$TOKEN_VAL" ]]; then
    CURL_TOKEN_CFG="$(mktemp /tmp/tg-tok-hdr.XXXXXX)"
    chmod 600 "$CURL_TOKEN_CFG"
    printf 'header = "X-Token: %s"\n' "$TOKEN_VAL" > "$CURL_TOKEN_CFG"
    CURL_AUTH=(-K "$CURL_TOKEN_CFG")
  fi
  HEALTH_MSG="等待服务端口响应超时，请用 journalctl 查看日志"
  HEALTH_OK=0
  for _ in $(seq 1 30); do
    if STATUS_JSON="$(curl --noproxy '*' -fsS -m 2 "${CURL_AUTH[@]}" "http://${PROBE_ADDR}:${GUI_PORT}/api/status" 2>/dev/null)"; then
      HEALTH_OK=1
      HEALTH_MSG="$(printf '%s' "$STATUS_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
accs = d.get("accounts") or []
logged = sum(1 for a in accs if a.get("status") == "上次已登录")
sch = (d.get("automation") or {}).get("settings") or {}
sch_time = sch.get("time") or ""
sch_tz = sch.get("timezone") or ""
sch_txt = f"每日 {sch_time} ({sch_tz})" if sch.get("enabled") else "未启用"
print(f"HTTP 握手成功 · 账号 {logged}/{len(accs)} 已就绪 · 定时计划: {sch_txt}")
' 2>/dev/null || echo "HTTP 握手成功")"
      break
    fi
    sleep 0.5
  done
  if [[ $HEALTH_OK -eq 0 ]]; then
    echo "==> [错误] 新版本服务探活失败（http://${PROBE_ADDR}:${GUI_PORT}/api/status 无响应），请执行 journalctl -u ${SERVICE_NAME} -n 60 --no-pager 排查" >&2
    exit 1
  fi
fi

# 部署与验收全部成功后清除旧目录备份
ROLLED_BAK=0
rm -rf "${INSTALL_DIR}.bak" 2>/dev/null || true

echo ""
echo "=========================================================="
echo "Telegram Checkin v${VERSION} (${TARGET}) 部署完成！"
echo "程序目录: ${INSTALL_DIR}"
echo "数据目录: ${DATA_DIR}"
echo "环境变量: ${ENV_FILE}"
echo "系统服务: ${SERVICE_NAME}.service"
echo "服务自检: ${HEALTH_MSG}"
if [[ "$GUI_HOST_CLEAN" == *:* ]]; then
  echo "监听地址: http://[${GUI_HOST_CLEAN}]:${GUI_PORT}"
else
  echo "监听地址: http://${GUI_HOST_CLEAN}:${GUI_PORT}"
fi
if [[ -n "$TOKEN_VAL" ]]; then
  if [[ $CREATED_ENV -eq 1 ]]; then
    echo "控制台初始访问令牌: ${TOKEN_VAL}"
  else
    echo "控制台已配置访问令牌（详见 ${ENV_FILE}）"
  fi
fi
case "$GUI_HOST_CLEAN" in
  127.0.0.1|localhost|::1)
    echo "访问方式: 请在本机执行 SSH 隧道后打开 http://127.0.0.1:${GUI_PORT}"
    echo "  ssh -L ${GUI_PORT}:127.0.0.1:${GUI_PORT} <用户>@<服务器IP>"
    ;;
  *)
    echo "访问方式: 已监听非回环地址，请确保防火墙/安全组已放行 ${GUI_PORT} 端口，并建议配合 HTTPS 反向代理及访问令牌使用"
    if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi 'Status: active'; then
      echo "  检测到 ufw 已开启，若需直连放行可执行: sudo ufw allow ${GUI_PORT}/tcp"
    fi
    if command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld 2>/dev/null; then
      echo "  检测到 firewalld 已开启，若需直连放行可执行: sudo firewall-cmd --permanent --add-port=${GUI_PORT}/tcp && sudo firewall-cmd --reload"
    fi
    ;;
esac
echo "管理命令:"
echo "  查看状态: sudo systemctl status ${SERVICE_NAME}"
echo "  快速巡检: sudo -u ${SERVICE_USER} ${INSTALL_DIR}/telegram-checkin --home ${DATA_DIR} --status"
echo "  查看日志: sudo journalctl -u ${SERVICE_NAME} -f"
echo "  导入迁移: sudo -u ${SERVICE_USER} ${INSTALL_DIR}/telegram-checkin --home ${DATA_DIR} --import-data /path/to/cloud-migration-bundle.zip"
echo "=========================================================="
