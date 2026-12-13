#!/bin/bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    printf '%s\n' 'Run this command with sudo.' >&2
    exit 1
fi

app=/opt/miab-mcp
origin_file=/etc/miab-mcp/oauth-origin
# shellcheck source=/dev/null
source /etc/mailinabox.conf
host=${PRIMARY_HOSTNAME:-}
if [[ ! $host =~ ^[a-z0-9][a-z0-9.-]+$ || ! -d "${STORAGE_ROOT:-}/www" ]]; then
    printf '%s\n' 'Could not identify the MIAB primary hostname and web directory.' >&2
    exit 1
fi
origin="https://$host"
include="$STORAGE_ROOT/www/$host.conf"
helper="$app/configure_oauth_proxy.py"
probe="$app/check_oauth_https.py"
exec 9>/run/lock/miab-mcp-oauth.lock
flock -x 9

web_update() {
    # Use the same private administration endpoint as MIAB v78 tools/web_update.
    curl --disable --noproxy '*' --silent --show-error --fail --max-time 30 --request POST --data POSTDATA \
        --user "$(</var/lib/mailinabox/api.key):" http://127.0.0.1:10222/web/update && nginx -t
}

check_https() {
    local result
    if python3 "$probe" "$host"; then return 0; else result=$?; fi
    if [[ "$result" != 44 ]]; then return "$result"; fi
    printf '%s\n' 'HTTPS route returned HTTP 404. Reloading nginx and checking again.' >&2
    nginx -t && systemctl reload nginx || return 1
    # nginx reload is asynchronous. Let the new workers start serving the route.
    for attempt in 1 2 3 4 5; do
        sleep 2
        if python3 "$probe" "$host"; then return 0; else result=$?; fi
        if [[ "$result" != 44 ]]; then return "$result"; fi
    done
    return "$result"
}

check_management() {
    local status
    status=$(curl --disable --noproxy '*' --silent --show-error --retry 5 --retry-connrefused --retry-delay 1 \
        --max-time 4 --output /dev/null --write-out '%{http_code}' http://127.0.0.1:18765/_internal/roundcube) || return 1
    if [[ "$status" != 401 ]]; then
        printf 'Roundcube management readiness check: HTTP %s, expected HTTP 401.\n' "$status" >&2
        return 1
    fi
}

rollback_activation() {
    if [[ "$prior_proxy" == no && "$proxy_configured" == yes ]]; then
        python3 "$helper" disable "$include" && web_update && systemctl reload nginx ||
            printf '%s\n' 'Could not restore the previous nginx configuration.' >&2
    fi
    if [[ "$prior_proxy" == no && "$prior_oauth" == no ]]; then
        systemctl stop miab-mcp-oauth.service || true
    fi
    if [[ "$new_origin" == yes ]]; then
        rm -f -- "$origin_file"
        systemctl restart miab-mcp.service || true
    fi
}

case "${1:-}" in
    enable)
        if [[ ! -r /etc/miab-mcp/roundcube.key ]]; then
            printf '%s\n' 'Enable the Roundcube plugin first.' >&2
            exit 1
        fi
        if [[ -e "$origin_file" && "$(cat -- "$origin_file")" != "$origin" ]]; then
            printf '%s\n' 'The configured OAuth issuer differs from the MIAB primary hostname.' >&2
            exit 1
        fi
        prior_proxy=no
        prior_oauth=no
        new_origin=no
        proxy_configured=no
        if python3 "$helper" enable "$include" --check; then prior_proxy=yes; fi
        if systemctl is-active --quiet miab-mcp-oauth.service; then prior_oauth=yes; fi
        if [[ ! -e "$origin_file" ]]; then
            printf '%s\n' "$origin" | install -o root -g miab-mcp -m 0640 /dev/stdin "$origin_file"
            new_origin=yes
        fi
        if ! systemctl restart miab-mcp.service || ! check_management || ! systemctl start miab-mcp-oauth.service ||
            ! curl --disable --noproxy '*' --silent --show-error --fail --retry 5 --retry-connrefused --retry-delay 1 --max-time 4 \
            http://127.0.0.1:18766/.well-known/oauth-authorization-server/miab-mcp |
            python3 -c 'import json, sys; sys.exit(json.load(sys.stdin).get("issuer") != sys.argv[1])' "$origin/miab-mcp"; then
            printf '%s\n' 'The local OAuth services failed to start or returned an unexpected issuer.' >&2
            rollback_activation
            exit 1
        fi
        if python3 "$helper" enable "$include"; then proxy_configured=yes; fi
        if [[ "$proxy_configured" == no ]] || ! web_update || ! check_https || ! systemctl enable miab-mcp-oauth.service; then
            printf '%s\n' 'OAuth activation could not be verified.' >&2
            rollback_activation
            exit 1
        fi
        printf '\nMCP URL: %s/miab-mcp/mcp\n' "$origin"
        ;;
    disable)
        systemctl disable --now miab-mcp-oauth.service
        python3 "$helper" disable "$include"
        web_update
        systemctl reload nginx
        rm -f -- "$origin_file"
        systemctl restart miab-mcp.service
        ;;
    *)
        printf '%s\n' 'Usage: oauth.sh enable|disable' >&2
        exit 2
        ;;
esac
