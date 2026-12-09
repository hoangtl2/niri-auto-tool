<p align="center">
  <img src="assets/dev.local.NiriAutoTool.svg" width="88" alt="Niri Auto Tool" />
</p>

<h1 align="center">Niri Auto Tool</h1>

<p align="center">
  Bộ công cụ desktop gọn nhẹ dành cho <strong>Fedora Linux + Niri (Wayland)</strong> — Auto Chat chạy ngầm trên Vesktop, Auto Click, Tải PDF Google Drive và PDF Studio kéo thả.
</p>

<p align="center">
  <code>Fedora Linux</code> · <code>Niri Wayland</code> · <code>GTK4 + WebKitGTK 6.0</code> · <code>Python 3.14</code>
</p>

---

## Tính năng

| Phím tắt | Công cụ | Mô tả |
|---|---|---|
| `Ctrl+1` | **Auto Chat (Vesktop CDP)** | Đa kịch bản độc lập, gửi tiếng Việt có dấu chạy ngầm không chiếm focus, hỗ trợ biến `{count}`, `{time}`, `{date}`, `{rand:a\|b\|c}`. |
| `Ctrl+2` | **Auto Click** | Click chuột trái/phải/giữa qua `ydotool` / `dotool`, chỉnh tốc độ (ms), độ lệch ngẫu nhiên, đếm ngược và tự dừng. |
| `Ctrl+3` | **Tải Drive** | Dán link/ID tải PDF view-only từ Google Drive qua Playwright (`2x` / `1x`), theo dõi tiến độ từng trang, mở thẳng sang PDF Studio. |
| `Ctrl+4` | **PDF Studio** | Nhập PDF/ảnh, kéo thả đổi thứ tự mượt (FLIP), xoay giữ nguyên văn bản, tách trang, nén Ghostscript và xuất PDF ↔ ảnh. |

Ngoài ra còn có **giao diện 2 cột Nordic Slate** (kèm 4 bảng màu *Forest Moss, Gruvbox Warm, Monochrome Swiss, Matcha Cream*), chế độ **Glass / Matte**, quản lý **Hồ sơ (Presets)** và **Chạy ngầm** khi đóng cửa sổ.

## Cài đặt nhanh

```bash
./install.sh          # Cài vào ~/.local/bin/niri-auto-tool (offline, không cần pip)
niri-auto-tool        # Mở ứng dụng (hoặc mở từ Fuzzel / Rofi / Wofi / GNOME)
```

- Cài `ydotool` cho **Auto Click** (chạy 1 lần trên Fedora): `bash scripts/setup-autoclick.sh`
- Gỡ cài đặt (giữ lại cấu hình): `./uninstall.sh`

<details>
<summary>Gói hệ thống cần thiết (nếu máy chưa có sẵn)</summary>

```bash
sudo dnf install python3 python3-gobject gtk4 libadwaita webkitgtk6.0 python3-websockets
# Cho PDF Studio & Tải Drive (tùy chọn):
sudo dnf install python3-pillow poppler-utils ghostscript
python3 -m playwright install chromium
```

</details>

## Tích hợp Niri & Waybar

Thêm vào `~/.config/niri/config.kdl`:

```kdl
binds {
    Mod+Shift+F8  { spawn "niri-auto-tool" "--toggle-chat"; }
    Mod+Shift+F9  { spawn "niri-auto-tool" "--toggle-click"; }
    Mod+Shift+F10 { spawn "niri-auto-tool" "--stop-all"; }
}
```

Module **Waybar** (CLI cũng hỗ trợ `--status`, `--status --json`, `--stop-all`):

```jsonc
"custom/niri-auto": {
    "exec": "niri-auto-tool --status --json",
    "return-type": "json",
    "interval": 2,
    "on-click": "niri-auto-tool --stop-all"
}
```

## Phím tắt trong ứng dụng

| Tổ hợp | Thao tác |
|---|---|
| `Ctrl+1` – `Ctrl+4` | Chuyển nhanh giữa Auto Chat, Auto Click, Tải Drive, PDF Studio |
| `Ctrl+L` | Mở / quay lại từ Nhật ký hoạt động |
| `Ctrl+Enter` | Bắt đầu / Dừng (hoặc Tải PDF / Xuất PDF theo tab hiện tại) |
| `Ctrl+Q` | Dừng toàn bộ và thoát hẳn |
