#!/usr/bin/env bash
# ==============================================================================
# Codebase Memory — Web Arayüzü Başlatıcı (Linux / macOS)
# ==============================================================================

set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BINARY="$DIR/codebase-memory-mcp"
URL="http://localhost:9749"

open_browser() {
    if command -v xdg-open &> /dev/null; then
        xdg-open "$URL" &> /dev/null &
    elif command -v open &> /dev/null; then
        open "$URL" &> /dev/null &
    elif command -v wslview &> /dev/null; then
        wslview "$URL" &> /dev/null &
    fi
}

if (curl -s --head http://localhost:9749 &> /dev/null) || (command -v nc &> /dev/null && nc -z localhost 9749 &> /dev/null); then
    echo "[BİLGİ] Sunucu zaten arka planda çalışıyor!"
    echo "[AÇILIYOR] Tarayıcıda açılıyor: $URL ..."
    open_browser
    exit 0
fi

if [ ! -f "$BINARY" ]; then
    bash "$DIR/install.sh"
fi

chmod +x "$BINARY" 2>/dev/null || true
echo "[1/2] Web Arayüzü Tarayıcıda Açılıyor ($URL)..."
open_browser

echo "[2/2] Sunucu Başlatılıyor..."
"$BINARY"
