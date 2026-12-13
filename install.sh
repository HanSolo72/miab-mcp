#!/bin/bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    printf '%s\n' 'Run this installer with sudo.' >&2
    exit 1
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
app_dir=/opt/miab-mcp
config_dir=/etc/miab-mcp
unit_path=/etc/systemd/system/miab-mcp.service

if systemctl is-active --quiet miab-mcp.service || systemctl is-active --quiet miab-mcp-oauth.service; then
    printf '%s\n' 'Stop miab-mcp.service and miab-mcp-oauth.service (if installed) before reinstalling MIAB-MCP.' >&2
    exit 1
fi

if ! id miab-mcp >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin miab-mcp
fi

install -d -o root -g root -m 0755 "$app_dir" "$app_dir/miab_mcp"
install -d -o root -g miab-mcp -m 0750 "$config_dir"
install -m 0644 miab_mcp/*.py miab_mcp/messages.json "$app_dir/miab_mcp/"
install -m 0644 requirements.txt "$app_dir/requirements.txt"
install -m 0755 roundcube.sh "$app_dir/roundcube.sh"
install -m 0755 oauth.sh "$app_dir/oauth.sh"
install -m 0755 setup.sh "$app_dir/setup.sh"
install -m 0644 tools/configure_oauth_proxy.py "$app_dir/configure_oauth_proxy.py"
install -m 0644 tools/check_oauth_https.py "$app_dir/check_oauth_https.py"
install -m 0644 tools/configure_roundcube.py "$app_dir/configure_roundcube.py"
install -d -m 0755 "$app_dir/roundcube/miab_mcp/localization"
install -m 0644 roundcube/miab_mcp/VERSION roundcube/miab_mcp/miab_mcp.{php,js,css} "$app_dir/roundcube/miab_mcp/"
install -m 0644 roundcube/miab_mcp/localization/*.inc "$app_dir/roundcube/miab_mcp/localization/"
python3 -m venv "$app_dir/.venv"
"$app_dir/.venv/bin/python" -m pip --isolated --disable-pip-version-check install \
    --index-url https://pypi.org/simple --require-hashes -r "$app_dir/requirements.txt"

install -o root -g root -m 0644 deploy/miab-mcp.service "$unit_path"
install -o root -g root -m 0644 deploy/miab-mcp-oauth.service /etc/systemd/system/miab-mcp-oauth.service
systemctl daemon-reload
printf 'Installed MIAB-MCP v%s.\n' "$(cat "$app_dir/roundcube/miab_mcp/VERSION")"
if [[ -f "$config_dir/config.json" ]]; then
    printf '%s\n' 'MIAB-MCP installed. Existing configuration retained.'
else
    printf '%s\n' 'MIAB-MCP installed. Configure the IMAP host before activating the Roundcube integration.'
fi
