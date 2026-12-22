#!/bin/bash
# Installs or updates Finance Tracker on Unraid. Your data is kept.
# Plain Docker, because Unraid has no Compose by default. Keep the options in step with compose.yaml.
set -euo pipefail

main() {
    local name=finance-tracker dir=${DIR:-} parent src
    if [ -z "$dir" ]; then
        # /mnt/user is missing while the array is stopped, and anything written there would be lost.
        [ -d /mnt/user/appdata ] || { echo "No /mnt/user/appdata. Start the array, or set DIR to a folder for the data." >&2; exit 1; }
        dir=/mnt/user/appdata/$name
        # SQLite is safer directly on the pool than through /mnt/user, but never leave existing data behind.
        [ ! -d /mnt/cache/appdata ] || { [ -d "$dir/data" ] && [ ! -d "/mnt/cache/appdata/$name/data" ]; } || dir=/mnt/cache/appdata/$name
    fi

    src=$(mktemp -d)
    trap "rm -rf '$src'" EXIT
    echo "Downloading and building..."
    curl -fsSL "https://github.com/yurushia/$name/archive/refs/heads/main.tar.gz" | tar xz -C "$src" --strip-components=1
    docker build -t "$name" "$src"

    mkdir -p "$dir/data"
    if docker container inspect "$name" >/dev/null 2>&1; then
        docker stop "$name" >/dev/null
        docker rm "$name" >/dev/null
    fi
    chown -R 10001:10001 "$dir/data"
    chmod 700 "$dir/data"
    docker run -d --name "$name" --init --restart unless-stopped -p 28418:28418 \
        -e TZ_NAME=Asia/Singapore -v "$dir/data:/data" \
        --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true "$name" >/dev/null

    for _ in $(seq 30); do
        if curl -fs -m 2 -o /dev/null http://localhost:28418/api/me; then
            echo "Ready. Open http://$(hostname):28418 (or use the server's IP) and choose a password now."
            echo "Your data is in $dir/data"
            return
        fi
        sleep 1
    done
    echo "It didn't start. The last log lines:" >&2
    docker logs --tail 30 "$name" >&2
    exit 1
}

main
