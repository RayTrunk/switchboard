#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# SwitchBoard — Linux Installer (Debian / Ubuntu)
# Installs SwitchBoard into /opt/switchboard with a systemd autostart service.
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/RayTrunk/switchboard/main/install.sh | sudo bash
# ==============================================================================

REPO_URL="${SWITCHBOARD_REPO:-https://github.com/RayTrunk/switchboard.git}"
INSTALL_DIR="${SWITCHBOARD_DIR:-/opt/switchboard}"
SERVICE_USER="${SWITCHBOARD_USER:-switchboard}"
PORT_DEFAULT="8080"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root (e.g. sudo bash install.sh)."
  exit 1
fi

echo ""
echo "============================================================"
echo "  SwitchBoard — Installer (Debian/Ubuntu)"
echo "============================================================"
echo ""

# 1. Check prerequisites
for cmd in python3 curl git; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Installing missing prerequisite: $cmd"
    apt-get update -qq && apt-get install -y -qq "$cmd"
  fi
done

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
echo "[1/5] Detected Python ${PY_VER}"

# 2. Create dedicated system user
if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin "${SERVICE_USER}"
fi

# 3. Clone or update repository
echo "[2/5] Installing application into ${INSTALL_DIR}..."
if [[ -d "${INSTALL_DIR}/.git" ]]; then
  git -C "${INSTALL_DIR}" pull --ff-only
else
  mkdir -p "${INSTALL_DIR}"
  if [[ -f "./app/main.py" && -f "./requirements.txt" ]]; then
    cp -r ./app ./requirements.txt ./.env.example "${INSTALL_DIR}/"
  else
    git clone "${REPO_URL}" "${INSTALL_DIR}"
  fi
fi

# 4. Setup Python virtual environment (works even without python3-venv ensurepip)
echo "[3/5] Setting up Python virtual environment..."
cd "${INSTALL_DIR}"
if ! python3 -m venv .venv 2>/dev/null; then
  rm -rf .venv
  python3 -m venv --without-pip .venv
  curl -fsSL https://bootstrap.pypa.io/get-pip.py | ./.venv/bin/python3 -q
fi
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -r requirements.txt

# 5. Interactive .env configuration (skipped if .env already exists)
if [[ ! -f "${INSTALL_DIR}/.env" ]]; then
  echo "[4/5] Configuring .env..."
  read -r -p "Run in Mock Mode first (no live 3CX required)? [y/N]: " USE_MOCK </dev/tty || USE_MOCK="n"
  if [[ "${USE_MOCK,,}" == "y" || "${USE_MOCK,,}" == "yes" ]]; then
    MOCK_MODE="true"
    THREECX_URL="https://pbx.example.com"
    THREECX_CLIENT_ID="switchboard"
    THREECX_API_KEY="replace-me"
  else
    MOCK_MODE="false"
    read -r -p "3CX V20 Base URL (e.g. https://pbx.example.com): " THREECX_URL </dev/tty
    read -r -p "3CX OAuth2 Client ID: " THREECX_CLIENT_ID </dev/tty
    read -r -s -p "3CX OAuth2 API Key (Client Secret): " THREECX_API_KEY </dev/tty
    echo ""
  fi

  GEN_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(16))')"
  read -r -p "Admin username [admin]: " ADMIN_USER </dev/tty || ADMIN_USER="admin"
  ADMIN_USER="${ADMIN_USER:-admin}"
  read -r -p "Admin password [auto-generated]: " ADMIN_PASS </dev/tty || ADMIN_PASS=""
  ADMIN_PASS="${ADMIN_PASS:-${GEN_PASS}}"
  read -r -p "Listen port [${PORT_DEFAULT}]: " PORT </dev/tty || PORT="${PORT_DEFAULT}"
  PORT="${PORT:-${PORT_DEFAULT}}"

  cat > "${INSTALL_DIR}/.env" <<EOF
THREECX_URL=${THREECX_URL}
THREECX_CLIENT_ID=${THREECX_CLIENT_ID}
THREECX_API_KEY=${THREECX_API_KEY}
ADMIN_USER=${ADMIN_USER}
ADMIN_PASS=${ADMIN_PASS}
MOCK_MODE=${MOCK_MODE}
HOST=0.0.0.0
PORT=${PORT}
DATABASE_PATH=${INSTALL_DIR}/data/wallboard.db
FAST_POLL_INTERVAL_SEC=3
SLOW_POLL_INTERVAL_SEC=45
HEARTBEAT_INTERVAL_SEC=15
LOG_LEVEL=INFO
VERIFY_SSL=true
EOF
  chmod 600 "${INSTALL_DIR}/.env"
else
  echo "[4/5] Keeping existing ${INSTALL_DIR}/.env"
  PORT="$(grep -E '^PORT=' "${INSTALL_DIR}/.env" | head -n1 | cut -d= -f2 | tr -d '[:space:]' || echo "${PORT_DEFAULT}")"
  PORT="${PORT:-${PORT_DEFAULT}}"
fi

if ! [[ "${PORT}" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "Invalid PORT '${PORT}' in .env — falling back to ${PORT_DEFAULT}."
  PORT="${PORT_DEFAULT}"
fi

mkdir -p "${INSTALL_DIR}/data"
chown -R root:root "${INSTALL_DIR}"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${INSTALL_DIR}/data"
chown root:"${SERVICE_USER}" "${INSTALL_DIR}/.env"
chmod 640 "${INSTALL_DIR}/.env"

# 6. Install and start systemd service
echo "[5/5] Installing systemd service (switchboard.service)..."
cat > /etc/systemd/system/switchboard.service <<EOF
[Unit]
Description=SwitchBoard (3CX V20 Wallboard & Admin Suite)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
EnvironmentFile=${INSTALL_DIR}/.env
ExecStart=${INSTALL_DIR}/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now switchboard.service
sleep 3

HOST_IP="$(hostname -I | awk '{print $1}')"
echo ""
echo "============================================================"
echo "  SwitchBoard is running!"
echo "  Admin UI : http://${HOST_IP}:${PORT}/admin"
echo "  Health   : http://${HOST_IP}:${PORT}/health"
echo "  Logs     : journalctl -u switchboard -f"
echo "============================================================"
if [[ -n "${ADMIN_PASS:-}" ]]; then
  echo "  Admin User: ${ADMIN_USER}  |  Admin Pass: ${ADMIN_PASS}"
fi
echo ""
