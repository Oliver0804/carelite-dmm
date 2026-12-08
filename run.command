#!/bin/zsh
# macOS：雙擊即可啟動 CareLite DMM
cd "$(dirname "$0")"
exec uv run carelite-dmm
