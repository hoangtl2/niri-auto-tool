#!/usr/bin/env bash
set -euo pipefail

echo "=== Cài đặt và cấu hình ydotool cho Auto Click trên Fedora + Niri ==="
sudo dnf install -y ydotool

# Cho phép nhóm 'input' truy cập /dev/uinput để ydotoold chạy dưới quyền user
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | \
  sudo tee /etc/udev/rules.d/80-uinput.rules >/dev/null

sudo udevadm control --reload-rules
sudo udevadm trigger /dev/uinput || true
sudo usermod -aG input "$USER"

systemctl --user daemon-reload
systemctl --user enable --now ydotool || true

echo ""
echo "Hoàn tất! Nếu vừa thêm vào nhóm input hoặc rule mới, hãy khởi động lại phiên đăng nhập nếu ydotoold báo lỗi quyền."
echo "Kiểm tra nhanh: systemctl --user status ydotool"
