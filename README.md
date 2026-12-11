<div align="center">
  <img src="assets/dev.local.NiriAutoTool.png" width="84" alt="Niri Auto Tool" />
  <h1>Niri Auto Tool</h1>
  <p>
    <strong>Bộ công cụ desktop gọn nhẹ cho Fedora Linux + Niri (Wayland)</strong><br />
    Auto Chat nền trên Vesktop · Auto Click · Tải PDF Drive · PDF Studio · Local Drop qua QR LAN
  </p>
  <p>
    <img src="https://img.shields.io/badge/Fedora-Linux-51A2DA?style=flat-square&logo=fedora&logoColor=white" alt="Fedora Linux" />
    <img src="https://img.shields.io/badge/Niri-Wayland-70B5D9?style=flat-square" alt="Niri Wayland" />
    <img src="https://img.shields.io/badge/GTK4-WebKitGTK_6.0-52B788?style=flat-square" alt="GTK4 + WebKitGTK 6.0" />
    <img src="https://img.shields.io/badge/Local--Only-Zero_Cloud-6CC49B?style=flat-square" alt="Local Only" />
    <img src="https://img.shields.io/badge/Lang-VI_%2F_EN-9CB0C7?style=flat-square" alt="VI / EN" />
  </p>
</div>

---

## Công cụ tích hợp

| Phím tắt | Công cụ | Tính năng nổi bật |
| :---: | :--- | :--- |
| `Ctrl+1` | **Auto Chat** | Đa kịch bản chạy ngầm qua Vesktop CDP bền vững (`{count}`, `{time}`, `{date}`, `{rand:a\|b\|c}`). **Tự dừng an toàn** theo từ khóa (tự lọc ký tự ẩn `\u200b`) kèm thông báo khẩn cấp. |
| `Ctrl+2` | **Auto Click** | Click trái/phải/giữa qua `ydotool` / `dotool` (pipe bền vững, không spawn tiến trình lặp), chỉnh chu kỳ `ms`, độ lệch ngẫu nhiên, đếm ngược và giới hạn tự dừng. |
| `Ctrl+3` | **Tải Drive** | Dán link/ID tải PDF view-only (`2x` / `1x`), stream từng trang ra đĩa siêu nhẹ RAM, tự giải phóng Chromium trước khi ghép, đẩy 1 chạm sang PDF Studio hoặc Local Drop. |
| `Ctrl+4` | **PDF Studio** | Kéo thả mượt vật lý FLIP, chọn nhanh (`Shift+Click`, Chẵn/Lẻ/Đảo chọn, dải `1-5, 8`), **Undo/Redo 30 bước**, **Quick Preview Lightbox** (`Space`/nhấp đúp), xoay giữ nguyên chữ, nén Ghostscript, tách mỗi `N` trang, đóng dấu số trang `1 / N` & watermark chéo, xuất PDF ↔ ảnh. |
| `Ctrl+5` | **Local Drop** | Truyền tệp & ghi chú 2 chiều Laptop ↔ Điện thoại qua **QR Wi-Fi / Hotspot LAN** hoàn toàn offline, giữ chất lượng gốc, không cần cài app hay Internet, mở thẳng tệp nhận vào PDF Studio. |

---

## Điểm nhấn thiết kế & hiệu năng

- **Liquid Glass UI:** Thanh điều hướng nổi gọn gàng, 5 bảng màu (*Nordic, Forest, Amber, Monochrome, Matcha Light*), chuyển nhanh **Glass / Matte**, quản lý **Hồ sơ (Presets)** và song ngữ **VI / EN**.
- **Nhẹ RAM & mượt khi chạy lâu:** Thumbnail PDF Studio lưu đĩa qua scheme cục bộ `niri-thumb://` (không nhồi Base64 trong RAM), tự **ngủ đông WebKit** khi đóng về nền hoặc mất focus sau 3 phút (khi bật **Chạy ngầm**) trong khi tác vụ nền vẫn hoạt động bình thường.
- **Chuẩn hệ sinh thái Wayland:** Thông báo trực tiếp qua `org.freedesktop.Notifications` (tương thích `inir-shell`, `mako`, `dunst`, `swaync`) và điều khiển không cần mở cửa sổ qua Unix socket IPC.

---

## Cài đặt nhanh

```bash
./install.sh          # Cài vào ~/.local/bin/niri-auto-tool (offline, không cần pip)
niri-auto-tool        # Khởi chạy ứng dụng (hoặc mở từ Fuzzel / Rofi / Wofi)
```

- Thiết lập `ydotool` cho **Auto Click** (chạy 1 lần): `bash scripts/setup-autoclick.sh`
- Gỡ cài đặt: `./uninstall.sh`

<details>
<summary><strong>Gói hệ thống cần thiết (nếu máy chưa có sẵn)</strong></summary>

```bash
# Lõi ứng dụng
sudo dnf install python3 python3-gobject gtk4 libadwaita webkitgtk6.0 python3-websockets

# Tùy chọn cho PDF Studio & Tải Drive
sudo dnf install python3-pillow poppler-utils ghostscript
python3 -m playwright install chromium
```

</details>

---

## Tích hợp Niri & Waybar

CLI hỗ trợ điều khiển trực tiếp từ phím tắt hệ thống: `--toggle-chat`, `--toggle-click`, `--stop-all`, `--status --json`.

```kdl
// ~/.config/niri/config.kdl
binds {
    Mod+Shift+F8  { spawn "niri-auto-tool" "--toggle-chat"; }
    Mod+Shift+F9  { spawn "niri-auto-tool" "--toggle-click"; }
    Mod+Shift+F10 { spawn "niri-auto-tool" "--stop-all"; }
}
```

<details>
<summary><strong>Cấu hình mô-đun Waybar</strong></summary>

```jsonc
"custom/niri-auto": {
    "exec": "niri-auto-tool --status --json",
    "return-type": "json",
    "interval": 2,
    "on-click": "niri-auto-tool --stop-all"
}
```

</details>

---

## Phím tắt

| Tổ hợp | Thao tác |
| :--- | :--- |
| `Ctrl+1` – `Ctrl+5` | Chuyển nhanh giữa Auto Chat, Auto Click, Tải Drive, PDF Studio, Local Drop |
| `Ctrl+Enter` | Bắt đầu / Dừng (hoặc Tải PDF / Xuất PDF / Bật Local Drop theo tab hiện tại) |
| `Space` / Nhấp đúp | Mở nhanh **Quick Preview Lightbox** trong PDF Studio (`←/→`, `L/R`, `S`, `Del`, `Esc`) |
| `Ctrl+Z` / `Ctrl+Shift+Z` / `Ctrl+Y` | Hoàn tác / Làm lại trong PDF Studio |
| `Ctrl+L` | Mở / quay lại từ Nhật ký hoạt động |
| `Ctrl+Q` | Dừng toàn bộ tác vụ và thoát hẳn |
