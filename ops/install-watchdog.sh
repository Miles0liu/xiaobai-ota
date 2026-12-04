#!/usr/bin/env bash
# Explicit opt-in installer / uninstaller for com.example.xb-ota-watchdog LaunchAgent.
# Runs daily at 09:00 local time to check Keychain certs, Xcode profiles, TLS certs, and /healthz.
# Secrets remain in .local/ota.env (chmod 600) and are never copied into ~/Library/LaunchAgents/.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LABEL="com.example.xb-ota-watchdog"
TEMPLATE_PLIST="${SCRIPT_DIR}/${LABEL}.plist"
LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
TARGET_PLIST="${LAUNCH_AGENTS_DIR}/${LABEL}.plist"
LOG_DIR="${REPO_ROOT}/.local/logs"
USER_UID="$(id -u)"
DOMAIN="gui/${USER_UID}"

usage() {
    cat <<EOF
Usage: $(basename "$0") <command> [options]

Commands:
  install [--apps-config <path>]   Install and activate daily 09:00 LaunchAgent (${LABEL})
  uninstall                        Stop and remove LaunchAgent (${LABEL})
  status                           Show LaunchAgent installation and launchd status
  test-run [--report-to-server]    Run xb-ota-doctor.py once synchronously (without enabling LaunchAgent)

Notes:
  - Does NOT print or store any tokens in the LaunchAgent plist.
  - Ensure ${REPO_ROOT}/.local/ota.env (chmod 600) contains OTA_SERVER_URL and OTA_ADMIN_TOKEN
    before enabling --report-to-server.
EOF
}

render_plist() {
    local apps_config="${1:-}"
    /usr/bin/python3 - "${TEMPLATE_PLIST}" "${TARGET_PLIST}" "${REPO_ROOT}" "${HOME}" "${apps_config}" <<'PY'
import plistlib
import sys
from pathlib import Path

template_path, target_path, repo_root, home_dir, apps_config = sys.argv[1:6]
with open(template_path, "rb") as f:
    data = plistlib.load(f)

prog_args = [
    "/usr/bin/python3",
    str(Path(repo_root) / "ops" / "xb-ota-doctor.py"),
    "--json",
    "--report-to-server",
]
if apps_config:
    prog_args.extend(["--check-apps-config", str(Path(apps_config).resolve())])

data["ProgramArguments"] = prog_args
data["WorkingDirectory"] = repo_root
data["EnvironmentVariables"]["HOME"] = home_dir
data["StandardOutPath"] = str(Path(repo_root) / ".local" / "logs" / "watchdog.out.log")
data["StandardErrorPath"] = str(Path(repo_root) / ".local" / "logs" / "watchdog.err.log")

with open(target_path, "wb") as f:
    plistlib.dump(data, f, fmt=plistlib.FMT_XML, sort_keys=False)
PY
}

cmd_install() {
    local apps_config=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --apps-config)
                apps_config="${2:-}"
                shift 2
                ;;
            *)
                echo "[ERROR] Unknown option for install: $1" >&2
                usage >&2
                exit 2
                ;;
        esac
    done

    if [[ ! -f "${TEMPLATE_PLIST}" ]]; then
        echo "[ERROR] Template plist not found: ${TEMPLATE_PLIST}" >&2
        exit 1
    fi
    if [[ -n "${apps_config}" && ! -f "${apps_config}" ]]; then
        echo "[ERROR] Apps config file not found: ${apps_config}" >&2
        exit 1
    fi

    mkdir -p "${LAUNCH_AGENTS_DIR}" "${LOG_DIR}"
    chmod 700 "${LOG_DIR}"

    render_plist "${apps_config}"
    chmod 644 "${TARGET_PLIST}"

    echo "[INFO] Validating rendered plist..."
    plutil -lint "${TARGET_PLIST}"

    if launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
        echo "[INFO] Unloading existing ${LABEL} before reloading..."
        launchctl bootout "${DOMAIN}/${LABEL}" || true
    fi

    echo "[INFO] Loading ${LABEL} into ${DOMAIN}..."
    launchctl bootstrap "${DOMAIN}" "${TARGET_PLIST}"
    launchctl enable "${DOMAIN}/${LABEL}" || true

    echo "[OK] Installed and enabled ${LABEL} (daily at 09:00)."
    echo "     Plist: ${TARGET_PLIST}"
    echo "     Logs:  ${LOG_DIR}/watchdog.{out,err}.log"
    if [[ ! -f "${REPO_ROOT}/.local/ota.env" ]]; then
        echo "[WARN] ${REPO_ROOT}/.local/ota.env not found yet."
        echo "       Create it (chmod 600) with OTA_SERVER_URL and OTA_ADMIN_TOKEN so --report-to-server succeeds."
    fi
}

cmd_uninstall() {
    if launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
        echo "[INFO] Stopping ${LABEL}..."
        launchctl bootout "${DOMAIN}/${LABEL}" || true
    else
        echo "[INFO] ${LABEL} is not currently loaded in launchd."
    fi

    if [[ -f "${TARGET_PLIST}" ]]; then
        rm -f "${TARGET_PLIST}"
        echo "[OK] Removed ${TARGET_PLIST}"
    else
        echo "[INFO] No installed plist found at ${TARGET_PLIST}"
    fi
}

cmd_status() {
    echo "Label:        ${LABEL}"
    echo "Target plist: ${TARGET_PLIST} ($( [[ -f "${TARGET_PLIST}" ]] && echo "present" || echo "not installed" ))"
    echo "Log dir:      ${LOG_DIR}"
    if launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
        echo "launchd:      LOADED"
        launchctl print "${DOMAIN}/${LABEL}" | grep -E "state =|last exit code =|runs =" || true
    else
        echo "launchd:      NOT LOADED"
    fi
}

cmd_test_run() {
    echo "[INFO] Running one-shot doctor check..."
    /usr/bin/python3 "${SCRIPT_DIR}/xb-ota-doctor.py" "$@"
}

if [[ $# -lt 1 ]]; then
    usage
    exit 2
fi

subcmd="$1"
shift
case "${subcmd}" in
    install)
        cmd_install "$@"
        ;;
    uninstall)
        cmd_uninstall "$@"
        ;;
    status)
        cmd_status "$@"
        ;;
    test-run)
        cmd_test_run "$@"
        ;;
    -h|--help|help)
        usage
        ;;
    *)
        echo "[ERROR] Unknown command: ${subcmd}" >&2
        usage >&2
        exit 2
        ;;
esac
