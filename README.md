<p align="center">
  <img src="assets/dev.local.NiriAutoTool.png" width="88" alt="Niri Auto Tool" />
</p>

<h1 align="center">Niri Auto Tool</h1>

<p align="center">
  Bộ công cụ desktop gọn nhẹ cho <strong>Fedora Linux + Niri (Wayland)</strong> — Auto Chat chạy ngầm trên Vesktop, Auto Click, Tải PDF Google Drive và PDF Studio kéo thả.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Fedora-Linux-51A2DA?style=flat-square&logo=fedora&logoColor=white" alt="Fedora Linux" />
  <img src="https://img.shields.io/badge/Niri-Wayland-70B5D9?style=flat-square" alt="Niri Wayland" />
  <img src="https://img.shields.io/badge/GTK4-WebKitGTK_6.0-52B788?style=flat-square" alt="GTK4 + WebKitGTK 6.0" />
  <img src="https://img.shields.io/badge/Lang-VI_%2F_EN-9CB0C7?style=flat-square" alt="VI / EN" />
</p>

---

## Tính năng chính

| Phím tắt | Công cụ | Điểm nổi bật |
|---|---|---|
| `Ctrl+1` | **Auto Chat** | Đa kịch bản độc lập gửi ngầm qua Vesktop CDP (hỗ trợ `{count}`, `{time}`, `{date}`, `{rand:a\|b\|c}`), **Tự dừng an toàn** khi phát hiện từ khóa cảnh báo (tự lọc ký tự ẩn `\u200b`) kèm popup khẩn cấp. |
| `Ctrl+2` | **Auto Click** | Click trái/phải/giữa qua `ydotool` / `dotool`, chỉnh chu kỳ (ms), độ lệch ngẫu nhiên, đếm ngược và giới hạn tự dừng. |
| `Ctrl+3` | **Tải Drive** | Dán link/ID tải PDF view-only từ Google Drive (`2x` / `1x`), theo dõi từng trang, mở thẳng sang PDF Studio. |
| `Ctrl+4` | **PDF Studio** | Kéo thả sắp xếp trang mượt với vật lý FLIP, xoay trang giữ nguyên chữ, chọn lọc/tách trang, nén Ghostscript và xuất PDF ↔ ảnh. |

- **Liquid Glass UI:** Thanh điều hướng nổi gọn gàng, 5 bảng màu (*Nordic, Forest, Amber, Monochrome, Matcha Light*), chế độ **Glass / Matte**, **Hồ sơ (Presets)** và chuyển **VI / EN**.
- **Ngủ đông nền tiết kiệm RAM:** Bật **Chạy ngầm** sẽ tự giải phóng WebView khi đóng cửa sổ (`~119 MB` PSS) trong khi các tác vụ nền vẫn chạy liên tục.
- **Thông báo gốc Wayland:** Đẩy trực tiếp qua `org.freedesktop.Notifications` (tương thích `inir-shell`, `mako`, `dunst`, `swaync`), có nút thử thông báo 1 chạm.

## Cài đặt nhanh

```bash
./install.sh          # Cài vào ~/.local/bin/niri-auto-tool (offline, không cần pip)
niri-auto-tool        # Mở ứng dụng (hoặc từ Fuzzel / Rofi / Wofi)
```

- Cài `ydotool` cho **Auto Click** (chạy 1 lần): `bash scripts/setup-autoclick.sh` · Gỡ cài đặt: `./uninstall.sh`

<details>
<summary>Gói hệ thống cần thiết (nếu máy chưa cài sẵn)</summary>

```bash
sudo dnf install python3 python3-gobject gtk4 libadwaita webkitgtk6.0 python3-websockets
# Tùy chọn cho PDF Studio & Tải Drive:
sudo dnf install python3-pillow poppler-utils ghostscript
python3 -m playwright install chromium
```

</details>

## Tích hợp Niri & Waybar

Thêm vào `~/.config/niri/config.kdl` (CLI hỗ trợ `--toggle-chat`, `--toggle-click`, `--stop-all`, `--status --json`):

```kdl
binds {
    Mod+Shift+F8  { spawn "niri-auto-tool" "--toggle-chat"; }
    Mod+Shift+F9  { spawn "niri-auto-tool" "--toggle-click"; }
    Mod+Shift+F10 { spawn "niri-auto-tool" "--stop-all"; }
}
```

```jsonc
"custom/niri-auto": {
    "exec": "niri-auto-tool --status --json",
    "return-type": "json",
    "interval": 2,
    "on-click": "niri-auto-tool --stop-all"
}
```

## Phím tắt

| Tổ hợp | Thao tác |
|---|---|
| `Ctrl+1` – `Ctrl+4` | Chuyển nhanh giữa Auto Chat, Auto Click, Tải Drive, PDF Studio |
| `Ctrl+L` | Mở / quay lại từ Nhật ký hoạt động |
| `Ctrl+Enter` | Bắt đầu / Dừng (hoặc Tải PDF / Xuất PDF theo tab hiện tại) |
| `Ctrl+Q` | Dừng toàn bộ và thoát hẳn |
