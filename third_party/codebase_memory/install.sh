#!/usr/bin/env bash
# ==============================================================================
# codebase-memory-mcp Linux / macOS İndirici ve Kurucu
# ==============================================================================

set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARCH="$(uname -m)"
OS="$(uname -s | tr '[:upper:]' '[:lower:]')"

if [ "$ARCH" = "x86_64" ]; then
    BIN_ARCH="x64"
elif [ "$ARCH" = "aarch64" ] || [ "$ARCH" = "arm64" ]; then
    BIN_ARCH="arm64"
else
    echo "[HATA] Desteklenmeyen mimari: $ARCH"
    exit 1
fi

TARGET="$DIR/codebase-memory-mcp"
URL="https://github.com/DeusData/codebase-memory-mcp/releases/latest/download/codebase-memory-mcp-${OS}-${BIN_ARCH}"

echo "[İNDİRİLİYOR] codebase-memory-mcp ($OS-$BIN_ARCH)..."
if curl -fsSL "$URL" -o "$TARGET" 2>/dev/null; then
    chmod +x "$TARGET"
    echo "[TAMAMLANDI] codebase-memory-mcp hazır: $TARGET"
else
    echo "[BİLGİ] Doğrudan indirme başarısız, resmi yükleyici deneniyor..."
    curl -fsSL https://raw.githubusercontent.com/DeusData/codebase-memory-mcp/main/install.sh | bash
fi
