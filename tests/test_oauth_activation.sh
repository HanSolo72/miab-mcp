#!/bin/bash
# Exercise the real activation flow with an isolated filesystem and simulated system commands.
set -euo pipefail

project=$(cd -- "$(dirname -- "$0")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
sed -e 's/\[\[ \$EUID -ne 0 \]\]/false/' \
    -e "s|/etc/mailinabox.conf|$scratch/miab.conf|" \
    -e "s|/etc/miab-mcp/|$scratch/etc/|g" \
    -e "s|/var/lib/mailinabox/api.key|$scratch/api.key|" \
    -e "s|/run/lock/miab-mcp-oauth.lock|$scratch/lock|" \
    "$project/oauth.sh" > "$scratch/oauth.sh"
printf 'PRIMARY_HOSTNAME=mail.example.test\nSTORAGE_ROOT=%q\n' "$scratch" > "$scratch/miab.conf"
export scratch scenario
mkdir "$scratch/etc" "$scratch/www"
touch "$scratch/etc/roundcube.key" "$scratch/api.key"

systemctl() {
    printf 'systemctl %s\n' "$*" >> "$scratch/events"
    if [[ "$1" == is-active ]]; then [[ "$scenario" == existing_failure ]]; fi
}
nginx() { printf 'nginx %s\n' "$*" >> "$scratch/events"; }
flock() { :; }
sleep() { printf 'wait %s\n' "$*" >> "$scratch/events"; }
curl() {
    if [[ "${*: -1}" == "http://127.0.0.1:18765/_internal/roundcube" ]]; then printf '%s' '401'; fi
    if [[ "${*: -1}" == *18766* ]]; then printf '%s\n' 'https://mail.example.test/miab-mcp'; fi
}
install() { cat > "${*: -1}"; }
python3() {
    case "$1" in
        -c) grep -Fxq "$3" ;;
        */configure_oauth_proxy.py)
            if [[ "${4:-}" == --check ]]; then [[ -f "$scratch/proxy" ]]
            elif [[ "$2" == enable ]]; then touch "$scratch/proxy"
            else rm -f -- "$scratch/proxy"
            fi
            ;;
        */check_oauth_https.py)
            printf 'probe %s\n' "$2" >> "$scratch/events"
            if [[ "$scenario" == already_working ]]; then return 0; fi
            if [[ "$scenario" == deferred_reload ]] && [[ $(grep -Fxc 'wait 2' "$scratch/events" || true) -ge 2 ]]; then
                return 0
            fi
            if [[ "$scenario" == unexpected_after_reload ]] && grep -Fxq 'wait 2' "$scratch/events"; then
                return 1
            fi
            printf '%s\n' 'HTTPS check at /miab-mcp/mcp: HTTP 404, expected HTTP 401.' >&2
            return 44
            ;;
        *) return 1 ;;
    esac
}
export -f systemctl nginx flock sleep curl install python3

run_activation() {
    : > "$scratch/events"
    bash "$scratch/oauth.sh" enable > "$scratch/output" 2>&1
}

scenario=already_working
run_activation
grep -q '^MCP URL:' "$scratch/output"
[[ $(grep -c '^probe ' "$scratch/events") == 1 ]]
[[ $(grep -c '^systemctl reload nginx$' "$scratch/events" || true) == 0 ]]

scenario=deferred_reload
run_activation
grep -q '^MCP URL:' "$scratch/output"
[[ $(grep -c '^probe ' "$scratch/events") == 3 ]]
[[ $(grep -c '^wait 2$' "$scratch/events") == 2 ]]
[[ $(grep -c '^systemctl reload nginx$' "$scratch/events") == 1 ]]

scenario=unexpected_after_reload
if run_activation; then exit 1; fi
[[ $(grep -c '^probe ' "$scratch/events") == 2 ]]
[[ $(grep -c '^wait 2$' "$scratch/events") == 1 ]]

scenario=existing_failure
if run_activation; then exit 1; fi
grep -q 'HTTPS check at /miab-mcp/mcp' "$scratch/output"
[[ $(grep -c '^MCP URL:' "$scratch/output" || true) == 0 ]]
[[ $(grep -c '^systemctl stop miab-mcp-oauth.service$' "$scratch/events" || true) == 0 ]]
[[ -f "$scratch/proxy" && -f "$scratch/etc/oauth-origin" ]]

rm -- "$scratch/proxy" "$scratch/etc/oauth-origin"
scenario=fresh_failure
if run_activation; then exit 1; fi
[[ $(grep -c '^MCP URL:' "$scratch/output" || true) == 0 ]]
[[ $(grep -c '^probe ' "$scratch/events") == 6 ]]
[[ $(grep -c '^wait 2$' "$scratch/events") == 5 ]]
grep -q '^systemctl stop miab-mcp-oauth.service$' "$scratch/events"
[[ ! -e "$scratch/proxy" && ! -e "$scratch/etc/oauth-origin" ]]

scenario=already_working
run_activation
[[ -f "$scratch/proxy" && -f "$scratch/etc/oauth-origin" ]]
: > "$scratch/events"
bash "$scratch/oauth.sh" disable > "$scratch/output" 2>&1
grep -qx 'systemctl disable --now miab-mcp-oauth.service' "$scratch/events"
grep -qx 'systemctl reload nginx' "$scratch/events"
[[ ! -e "$scratch/proxy" && ! -e "$scratch/etc/oauth-origin" ]]
grep -qx 'systemctl restart miab-mcp.service' "$scratch/events"
[[ -f "$scratch/etc/roundcube.key" ]]

run_activation
[[ -f "$scratch/proxy" && -f "$scratch/etc/oauth-origin" ]]
grep -q '^MCP URL:' "$scratch/output"

printf '%s\n' 'PASS: HTTPS activation, disable and re-enable, bounded retries after 404, and activation failure rollback.'
