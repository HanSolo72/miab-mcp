#!/bin/bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    printf '%s\n' 'Run this command with sudo.' >&2
    exit 1
fi

app=/opt/miab-mcp
rc=/usr/local/lib/roundcubemail
plugin="$rc/plugins/miab_mcp"
source_dir="$app/roundcube/miab_mcp"
config="$rc/config/config.inc.php"
service_key=/etc/miab-mcp/roundcube.key
web_dir=/etc/miab-mcp-roundcube
web_key="$web_dir/key"

case "${1:-}" in
    enable)
        php -n -l "$source_dir/miab_mcp.php"
        if ! php -r 'exit(function_exists("curl_init") ? 0 : 1);'; then
            printf '%s\n' 'Roundcube management requires the PHP cURL module.' >&2
            exit 1
        fi
        if [[ -e "$plugin" || -L "$plugin" ]]; then
            if [[ ! -L "$plugin" || "$(readlink -- "$plugin")" != "$source_dir" ]]; then
                printf '%s\n' 'Roundcube already has a different miab_mcp plugin at this path.' >&2
                exit 1
            fi
        fi
        install -d -o root -g www-data -m 0750 "$web_dir"
        if [[ ! -f "$service_key" ]]; then
            temporary_key=$(mktemp /etc/miab-mcp/.roundcube-key.XXXXXX)
            trap 'rm -f -- "${temporary_key:-}" "${temporary_web_key:-}"' EXIT
            python3 -c 'import secrets; print(secrets.token_hex(32))' > "$temporary_key"
            chown root:miab-mcp "$temporary_key"
            chmod 0640 "$temporary_key"
            mv -T -- "$temporary_key" "$service_key"
            temporary_key=
        fi
        temporary_web_key=$(mktemp "$web_dir/.key.XXXXXX")
        trap 'rm -f -- "${temporary_key:-}" "${temporary_web_key:-}"' EXIT
        install -o root -g www-data -m 0640 "$service_key" "$temporary_web_key"
        mv -T -- "$temporary_web_key" "$web_key"
        temporary_web_key=
        if [[ ! -L "$plugin" ]]; then
            ln -sT -- "$source_dir" "$plugin"
        fi
        python3 "$app/configure_roundcube.py" enable "$config"
        printf '%s\n' 'Roundcube plugin enabled. Open Settings → MCP access in Webmail.'
        ;;
    disable)
        python3 "$app/configure_roundcube.py" disable "$config"
        if [[ -L "$plugin" && "$(readlink -- "$plugin")" == "$source_dir" ]]; then
            rm -- "$plugin"
        fi
        rm -f -- "$service_key" "$web_key"
        printf '%s\n' 'Roundcube plugin disabled.'
        ;;
    *)
        printf '%s\n' 'Usage: roundcube.sh enable|disable' >&2
        exit 2
        ;;
esac
