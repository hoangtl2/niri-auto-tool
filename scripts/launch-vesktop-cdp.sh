#!/usr/bin/env bash
set -euo pipefail

PORT="${1:-9222}"
echo "Khởi chạy Vesktop (Flatpak) với Chrome DevTools Protocol trên cổng ${PORT}..."
echo "Lưu ý: Nếu Vesktop đang mở sẵn, hãy thoát hẳn (Quit) trước khi chạy lệnh này."
exec flatpak run dev.vencord.Vesktop --remote-debugging-port="${PORT}"
