#!/bin/bash
set -euo pipefail

app=/opt/miab-mcp
config=/etc/miab-mcp
state=/var/lib/miab-mcp
units=/etc/systemd/system
repository=https://github.com/HanSolo72/miab-mcp
action=${1:-install}
language=en

if (( $# == 3 )) && [[ $2 == --language ]]; then
    language=$3
elif (( $# > 1 )); then
    printf '%s\n' 'Usage: setup.sh [install|uninstall] [--language en|de]' >&2
    exit 2
fi

announce() {
    if [[ $language == de ]]; then
        printf '%s\n' "$2"
    else
        printf '%s\n' "$1"
    fi
}

if [[ $language != en && $language != de ]] || [[ $action != install && $action != uninstall ]]; then
    printf '%s\n' 'Usage: setup.sh [install|uninstall] [--language en|de]' >&2
    exit 2
fi
if (( EUID != 0 )) || [[ ! -r /etc/mailinabox.conf ]]; then
    announce 'Run this command as root on the Mail-in-a-Box server.' \
        'Führe diesen Befehl als root auf dem Mail-in-a-Box-Server aus.' >&2
    exit 1
fi

exec 9>/run/lock/miab-mcp-setup.lock
flock -x 9

if [[ $action == install ]]; then
    if [[ -e "$app" || -e "$config" || -e "$state" ||
          -e "$units/miab-mcp.service" || -e "$units/miab-mcp-oauth.service" ]]; then
        announce 'MIAB-MCP files already exist. Follow the upgrade guide or uninstall first.' \
            'MIAB-MCP-Dateien sind bereits vorhanden. Folge der Upgrade-Anleitung oder deinstalliere zuerst.' >&2
        exit 1
    fi
    if ! { exec 8</dev/tty; } 2>/dev/null; then
        announce 'Open an interactive terminal for the hostname prompt.' \
            'Öffne für die Abfrage des Hostnamens eine interaktive Konsole.' >&2
        exit 1
    fi

    download=$(mktemp -d)
    trap 'rm -rf -- "$download"' EXIT
    cd -- "$download"
    release_url=$(curl --disable -fsSL -o /dev/null -w '%{url_effective}' "$repository/releases/latest")
    if [[ ! $release_url =~ ^https://github\.com/HanSolo72/miab-mcp/releases/tag/v([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
        announce 'Could not identify the latest stable MIAB-MCP release.' \
            'Der aktuelle stabile MIAB-MCP-Release konnte nicht ermittelt werden.' >&2
        exit 1
    fi
    version=${BASH_REMATCH[1]}
    archive="miab-mcp-$version.tar.gz"
    release="$repository/releases/download/v$version"
    curl --disable -fsSL -o "$archive" "$release/$archive"
    curl --disable -fsSL -o "$archive.sha256" "$release/$archive.sha256"
    IFS=' ' read -r checksum filename < <(sed 's/\r$//' "$archive.sha256")
    if [[ ! $checksum =~ ^[a-fA-F0-9]{64}$ || $filename != "$archive" ]]; then
        announce 'The checksum file does not describe the selected archive.' \
            'Die Prüfsummendatei gehört nicht zum ausgewählten Archiv.' >&2
        exit 1
    fi
    printf '%s  %s\n' "$checksum" "$archive" | sha256sum --strict -c -
    tar -xzf "$archive"
    installed_packages=$(dpkg-query -W -f='${db:Status-Status}\n' python3-venv ca-certificates 2>/dev/null || true)
    if [[ $installed_packages != $'installed\ninstalled' ]]; then
        apt-get -o DPkg::Lock::Timeout=120 install -y --no-install-recommends python3-venv ca-certificates
    fi

    bash "miab-mcp-$version/install.sh"
    cd -- "$app"
    "$app/.venv/bin/python" -m miab_mcp.configure --language "$language" setup <&8
    bash "$app/roundcube.sh" enable
    bash "$app/oauth.sh" enable
    announce "MIAB-MCP $version installed successfully." "MIAB-MCP $version erfolgreich installiert."
    exit 0
fi

if [[ ! -e "$app" && ! -e "$config" && ! -e "$state" &&
      ! -e "$units/miab-mcp.service" && ! -e "$units/miab-mcp-oauth.service" ]]; then
    announce 'MIAB-MCP is already uninstalled.' 'MIAB-MCP ist bereits deinstalliert.'
    exit 0
fi

backup=$(mktemp -d /root/miab-mcp-backup.XXXXXX)
announce "Backup directory: $backup" "Sicherungsverzeichnis: $backup"
trap 'announce "Uninstallation stopped before completion." "Die Deinstallation wurde nicht abgeschlossen." >&2' ERR

bash "$app/oauth.sh" disable
bash "$app/roundcube.sh" disable
systemctl disable --now miab-mcp.service
nginx -t
listeners=$(ss -H -ltn '( sport = :18765 or sport = :18766 )')
if [[ -n $listeners ]]; then
    announce 'The MCP listener ports are still in use.' 'Die MCP-Ports sind noch belegt.' >&2
    exit 1
fi

for entry in "$app" "$config" "$state" /etc/miab-mcp-roundcube \
    "$units/miab-mcp.service" "$units/miab-mcp-oauth.service"; do
    if [[ -e "$entry" ]]; then
        case "$entry" in
            "$app") destination=app ;;
            "$config") destination=config ;;
            "$state") destination=state ;;
            *) destination=${entry##*/} ;;
        esac
        mv -T -- "$entry" "$backup/$destination"
    fi
done
systemctl daemon-reload
announce 'MIAB-MCP uninstalled successfully. Mailboxes and messages were preserved.' \
    'MIAB-MCP erfolgreich deinstalliert. Postfächer und Nachrichten bleiben erhalten.'
announce "Backup: $backup" "Sicherung: $backup"
announce 'Warning: The backup can contain the OAuth database and its decryption key. Protect it like mailbox passwords.' \
    'Warnung: Die Sicherung kann die OAuth-Datenbank und den zugehörigen Schlüssel enthalten. Schütze sie wie Postfachpasswörter.' >&2
