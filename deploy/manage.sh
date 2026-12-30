#!/usr/bin/env bash
# Native deployment only. Run explicitly with sudo bash deploy/manage.sh ACTION.
set -euo pipefail
umask 077

fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $(id -u) == 0 ]] || fail 'Run with sudo.'
[[ $(uname -s) == Linux ]] || fail 'Linux is required.'
action=${1:-}
guided=false
if [[ "$action" == guided-upgrade ]]; then
    [[ $# == 1 ]] || fail 'Guided upgrade takes no options.'
    guided=true
    action=upgrade
fi
case "$action" in install|upgrade|backup|rollback|uninstall) ;; *) fail 'Use install, upgrade, backup, rollback BACKUP_DIRECTORY, or uninstall.' ;; esac
app=/opt/pitblu-core
config=/etc/pitblu-core
state=/var/lib/pitblu-core
backups=/var/backups/pitblu-core
unit=/etc/systemd/system/pitblu-core.service
rule=/etc/polkit-1/rules.d/49-pitblu-core.rules
# Only replace a rule owned by this deployment.
if [[ "$action" != backup && ( -e "$rule" || -L "$rule" ) ]]; then
    [[ -f "$rule" && ! -L "$rule" ]] && grep -q '^// pitblu-core managed console[.]' "$rule" || fail 'Unrelated console rule. Inspect before continuing.'
fi
sync_rule() {
    local source=$1
    if [[ -f "$source" && -d "${rule%/*}" ]]; then
        install -o root -g root -m 0644 "$source" "$rule"
    elif [[ -f "$rule" ]]; then
        rm "$rule"
    fi
}
install_launcher=/usr/local/bin/pitblu-core-install
config_launcher=/usr/local/bin/pitblu-core-config
for directory in "$app" "$app/releases" "$config" "$state" "$backups"; do
    [[ ! -L "$directory" ]] || fail "Refusing symlink directory: $directory"
done
for file in "$state/state.sqlite3" "$config/config.yaml" "$config/environment" "$config/console.json" "$unit"; do
    [[ ! -L "$file" ]] || fail "Refusing symlink managed file: $file"
done
if [[ -e "$app/current" && ! -L "$app/current" ]]; then
    fail 'current must be a managed release symlink.'
fi
for program in python3 systemctl systemd-run runuser bluetoothctl flock; do
    command -v "$program" >/dev/null || fail "Missing prerequisite: $program"
done
exec 9>/run/lock/pitblu-core-deploy.lock
flock -n 9 || fail 'Another deployment operation is running.'

validate_release() {
    local resolved
    resolved=$(realpath -e "$1")
    [[ "$resolved" == "$app/releases/"* && -x "$resolved/venv/bin/pitblu-api" ]] || fail 'Invalid managed release.'
    printf '%s' "$resolved"
}

install_launcher_link() {
    local path=$1 target=$2 resolved launcher_name
    launcher_name=${target##*/}
    if [[ -e "$path" || -L "$path" ]]; then
        resolved=$(realpath -e "$path" 2>/dev/null || true)
        case "$resolved" in
            "$app/releases/"*/venv/bin/"$launcher_name") ;;
            *) fail "Refusing unrelated launcher: $path" ;;
        esac
    fi
    ln -sfn "$target" "$path"
}

remove_config_launcher() {
    local resolved
    if [[ -e "$config_launcher" || -L "$config_launcher" ]]; then
        resolved=$(realpath -e "$config_launcher" 2>/dev/null || true)
        [[ "$resolved" == "$app/releases/"*/venv/bin/pitblu-core-config ]] || \
            fail "Refusing unrelated launcher: $config_launcher"
        rm "$config_launcher"
    fi
}

backup() {
    local current
    current=$(validate_release "$app/current")
    install -d -m 0700 "$backups"
    backup_dir=$(mktemp -d "$backups/backup-XXXXXXXX")
    "$current/venv/bin/pitblu-state" backup "$state/state.sqlite3" "$backup_dir/state.sqlite3"
    cp -a "$config" "$backup_dir/config"
    cp "$unit" "$backup_dir/pitblu-core.service"
    printf '%s\n' "$current" > "$backup_dir/release"
    printf 'Protected backup: %s\n' "$backup_dir"
}

restore() {
    local source=$1 previous
    source=$(realpath -e "$source")
    [[ "$source" == "$backups/backup-"* && -f "$source/state.sqlite3" && -f "$source/release" ]] || fail 'Invalid backup directory.'
    previous=$(validate_release "$(< "$source/release")")
    # Verify before replacing any live file. The service must already be stopped.
    "$previous/venv/bin/python" -c 'import sqlite3,sys; c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True); assert c.execute("pragma integrity_check").fetchone()==("ok",); c.close()' "$source/state.sqlite3"
    install -o pitblu-core -g pitblu-core -m 0600 "$source/state.sqlite3" "$state/state.sqlite3"
    install -o root -g pitblu-core -m 0640 "$source/config/config.yaml" "$config/config.yaml"
    install -o root -g pitblu-core -m 0640 "$source/config/environment" "$config/environment"
    install -o root -g root -m 0644 "$source/pitblu-core.service" "$unit"
    sync_rule "$previous/49-pitblu-core.rules"
    ln -sfn "$previous" "$app/current"
    systemctl daemon-reload
}

case "$action" in
    backup)
        # SQLite snapshot is consistent while running. Avoid simultaneous config changes.
        backup
        exit 0
        ;;
    uninstall)
        systemctl disable --now pitblu-core.service
        sync_rule /dev/null
        remove_config_launcher
        if [[ -f "$unit" ]]; then
            mv "$unit" "$app/pitblu-core.service.disabled.$(date -u +%Y%m%dT%H%M%SZ)"
        fi
        systemctl daemon-reload
        printf 'Service uninstalled. Account, releases, configuration, state and backups preserved.\n'
        exit 0
        ;;
    rollback)
        [[ -n ${2:-} ]] || fail 'Supply the exact protected backup directory.'
        # Validate the requested target before stopping service.
        target=$(realpath -e "$2")
        [[ "$target" == "$backups/backup-"* && -f "$target/release" ]] || fail 'Invalid backup directory.'
        validate_release "$(< "$target/release")" >/dev/null
        systemctl stop pitblu-core.service
        backup
        restore "$target"
        systemctl start pitblu-core.service
        printf 'Rollback started. Verify health, authentication and physical readings.\n'
        exit 0
        ;;
esac

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
[[ -f "$source_dir/pyproject.toml" ]] || fail 'Run from the unpacked source release.'
if [[ "$action" == install ]]; then
    [[ ! -e "$app/current" && ! -L "$app/current" && ! -e "$state/state.sqlite3" && ! -e "$unit" ]] || fail 'Existing deployment detected; use upgrade or restore it explicitly.'
    mode=${2-token}
    [[ $# -le 2 || ( $# == 3 && "$3" == --simulate ) ]] || fail 'Unknown install option.'
    if [[ "$mode" == token && ! -t 1 ]]; then
        [[ ! -e /root/pitblu-core-initial-token && ! -L /root/pitblu-core-initial-token ]] || fail 'Secure the existing initial-token file before installing.'
    fi
    [[ "$mode" == token || "$mode" == none ]] || fail 'Choose token or none.'
    [[ ! -e "$config/config.yaml" && ! -e "$config/environment" && ! -e "$config/console.json" ]] || fail 'Existing configuration detected; inspect before installing.'
else
    validate_release "$app/current" >/dev/null
fi
getent group bluetooth >/dev/null || fail 'Install BlueZ and its bluetooth group first.'
if ! id pitblu-core >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$state" --no-create-home --shell /usr/sbin/nologin pitblu-core
fi
[[ $(id -u pitblu-core) != 0 ]] || fail 'Refusing privileged service account.'
account=$(getent passwd pitblu-core)
[[ "$account" == *":$state:/usr/sbin/nologin" ]] || fail 'Existing service account has unexpected home or login shell; inspect it manually.'
usermod -a -G bluetooth pitblu-core
install -d -o root -g root -m 0755 "$app" "$app/releases"
install -d -o root -g pitblu-core -m 0750 "$config"
install -d -o pitblu-core -g pitblu-core -m 0700 "$state"
release=$(mktemp -d "$app/releases/release-XXXXXXXX")
chmod 0755 "$release"
python3 -m venv "$release/venv"
"$release/venv/bin/python" -m pip install "$source_dir"
# Virtualenvs remain at their original absolute path; only current changes.
chmod -R a+rX "$release"
install -m 0644 "$source_dir/deploy/pitblu-core.service" "$release/pitblu-core.service"
install -m 0644 "$source_dir/deploy/49-pitblu-core.rules" "$release/49-pitblu-core.rules"
install -m 0644 "$source_dir/deploy/manage.sh" "$release/manage.sh"
# Use systemd itself to parse EnvironmentFile (never source it as shell code).
# Match the service's fixed environment; the file overrides these defaults.
managed_state() {
    systemd-run --quiet --wait --pipe --collect \
        --property=User=pitblu-core --property=Group=pitblu-core \
        --property=SupplementaryGroups=bluetooth \
        --property="WorkingDirectory=$state" \
        --property="EnvironmentFile=-$config/environment" \
        --setenv=PITBLU_MANAGED=true \
        --setenv="PITBLU_CONFIG_FILE=$config/config.yaml" \
        --setenv="PITBLU_DATABASE_PATH=$state/state.sqlite3" \
        --setenv=PYTHONDONTWRITEBYTECODE=1 --setenv=PYTHONUNBUFFERED=1 \
        "$release/venv/bin/pitblu-state" "$1" "$state/state.sqlite3"
}

if $guided; then
    [[ -f "$config/config.yaml" && -f "$config/environment" && -f "$state/state.sqlite3" ]] || fail 'Missing managed configuration or state. Inspect before upgrading.'
    adapter=$(managed_state upgrade-check) || fail 'Cannot verify managed adapter. Check protected settings and controller readiness.'
    case "$adapter" in
        simulated) printf 'Simulator selected. Synthetic readings only.\n' ;;
        physical) printf 'Physical Bluetooth controller powered.\n' ;;
        *) fail 'Cannot determine the installed adapter.' ;;
    esac
fi
if [[ ! -e "$config/config.yaml" ]]; then
    install -o root -g pitblu-core -m 0640 "$source_dir/deploy/config.yaml" "$config/config.yaml"
    if [[ "$action" == install && ${3-} == --simulate ]]; then
        sed -i '/^simulation:$/,+1 s/^  enabled: false$/  enabled: true/' "$config/config.yaml"
        grep -A1 '^simulation:$' "$config/config.yaml" | grep -qx '  enabled: true' || fail 'Cannot configure simulator.'
        printf 'Simulator selected. All thermometer readings are synthetic.\n'
    fi
fi
if [[ ! -e "$config/environment" ]]; then
    install -o root -g pitblu-core -m 0640 /dev/null "$config/environment"
fi
if [[ "$action" == upgrade ]]; then
    systemctl stop pitblu-core.service
    backup
    # Never silently restart an old binary against a partially migrated database.
    trap 'printf "Upgrade failed; service remains stopped. Restore backup: %s\n" "$backup_dir" >&2' ERR
else
    if [[ "$mode" == none ]]; then
        sed -i 's/^  mode: token$/  mode: none/' "$config/config.yaml"
        grep -qx '  mode: none' "$config/config.yaml" || fail 'Cannot configure local access.'
        runuser -u pitblu-core -- "$release/venv/bin/pitblu-state" initialise "$state/state.sqlite3"
    elif [[ -t 1 ]]; then
        runuser -u pitblu-core -- "$release/venv/bin/pitblu-state" bootstrap "$state/state.sqlite3"
    else
        runuser -u pitblu-core -- "$release/venv/bin/pitblu-state" initialise "$state/state.sqlite3"
        "$release/venv/bin/pitblu-state" provision "$state/state.sqlite3" "/root/pitblu-core-initial-token"
    fi
fi
endpoint=$(managed_state runtime-endpoint)
if $guided; then
    verified=$(managed_state upgrade-check)
    [[ "$verified" == "$adapter" ]] || fail 'Adapter changed during upgrade. Check protected settings before restarting.'
fi
[[ "$endpoint" =~ ^([46])\ ([0-9]{1,5})$ ]] || fail 'Invalid effective API endpoint.'
family=${BASH_REMATCH[1]}
port=${BASH_REMATCH[2]}
[[ "$port" =~ ^[0-9]{1,5}$ ]] && (( port >= 1 && port <= 65535 )) || fail 'Invalid effective API port.'
printf '%s\n' "$port" > "$release/api-port"
printf '%s\n' "$family" > "$release/api-family"
chmod 0644 "$release/api-port" "$release/api-family"
sync_rule "$release/49-pitblu-core.rules"
ln -sfn "$release" "$app/current"
install_launcher_link "$install_launcher" "$app/current/venv/bin/pitblu-core-install"
install_launcher_link "$config_launcher" "$app/current/venv/bin/pitblu-core-config"
install -m 0644 "$release/pitblu-core.service" "$unit"
systemctl daemon-reload
if [[ "$action" == upgrade ]]; then
    systemctl start pitblu-core.service
    trap - ERR
    printf 'Upgrade started. Verify systemctl status, health and authenticated telemetry.\n'
else
    printf 'Installed but not started. Start explicitly with: sudo systemctl enable --now pitblu-core\n'
fi
