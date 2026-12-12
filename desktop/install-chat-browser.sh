#!/bin/sh
# Install only in the existing chat container; never follow its host-exec symlink.
set -eu
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
podman exec --user 0 -i chat sh -c '
    set -eu
    test -x /usr/bin/host-spawn
    target=/usr/local/bin/xdg-open
    temporary=$(mktemp /usr/local/bin/.chat-xdg-open.XXXXXXXX)
    trap '\''rm -f -- "$temporary"'\'' EXIT HUP INT TERM
    cat > "$temporary"
    sh -n "$temporary"
    chmod 0755 "$temporary"
    if [ -e "$target" ] || [ -L "$target" ]; then
        backup="$target.before-chat-browser-$(date +%Y%m%d-%H%M%S)-$$"
        cp -a --no-dereference -- "$target" "$backup"
        printf "Backup: %s\n" "$backup"
    fi
    mv -Tf -- "$temporary" "$target"
    printf "Installed: chat:%s\n" "$target"
' < "$script_dir/chat-xdg-open"
