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
| `Ctrl+1` | **Auto Chat** | Đa kịch bản chạy ngầm qua Vesktop CDP, khóa kênh, **Tạm dừng / Tiếp tục** giữ bộ đếm. **Regex Stop Guard** hỗ trợ `re:...` và `/pattern/i`. Biến mẫu gồm `{count}`, `{time}`, `{date}`, `{rand:a\|b\|c}`, `{rand_num:min-max}`. |
| `Ctrl+2` | **Auto Click** | Gom lệnh click theo lô với `ydotool`, hỗ trợ `dotool`, khóa theo cửa sổ đang focus trên Niri. Chế độ Click đơn / Double-click / Hold / Auto Key, có chu kỳ, độ lệch ngẫu nhiên và giới hạn tự dừng. |
| `Ctrl+3` | **Tải Drive** | Hàng đợi nhiều link/ID PDF view-only, chọn dải trang, tự thử lại từng trang. Ghi từng trang ra đĩa ở mức `1x` / `2x`, chuyển tệp sang PDF Studio hoặc Local Drop. |
| `Ctrl+4` | **PDF Studio** | Kéo thả FLIP, chọn theo dải, Undo/Redo 30 bước, xem nhanh và chèn trang trắng. Xuất ảnh song song, lọc **Clean Scan / Grayscale**, đặt và gỡ mật khẩu bằng `gs`, ghép **N-up (2-in-1 / 4-in-1)**, nhớ thư mục lưu. Hỗ trợ nén, tách, đánh số trang và watermark. |
| `Ctrl+5` | **Local Drop** | Truyền tệp & ghi chú 2 chiều Laptop ↔ Điện thoại qua **QR Wi-Fi / Hotspot LAN** hoàn toàn offline, giữ chất lượng gốc, không cần cài app hay Internet, mở thẳng tệp nhận vào PDF Studio. |

---

## Điểm nhấn thiết kế & hiệu năng

- **Liquid Glass UI** với Dock v2 có nền chỉ báo trượt theo tab, **Command Palette** (`Ctrl+K`), 5 bảng màu, chế độ **Glass / Matte**, hồ sơ và song ngữ **VI / EN**.
- **Nhẹ RAM** nhờ thumbnail PDF Studio lưu trên đĩa qua `niri-thumb://`. Các phần hiển thị được cập nhật theo tab đang mở, hiệu ứng tạm ngưng khi mất focus. Khi bật **Chạy ngầm**, WebKit ngủ đông sau 3 phút mất focus hoặc khi đóng về nền, còn tác vụ nền vẫn chạy.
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
| `Ctrl+K` | Mở / đóng Command Palette. Dùng `↑` / `↓` để chọn lệnh, `Enter` để chạy, `Esc` để đóng |
| `Ctrl+Enter` | Bắt đầu / Dừng Auto Chat hoặc Auto Click, tải hàng đợi Drive, xuất PDF hoặc bật / tắt Local Drop theo tab |
| `Space` / Nhấp đúp | Mở nhanh **Quick Preview Lightbox** trong PDF Studio (`←/→`, `L/R`, `S`, `Del`, `Esc`) |
| `Ctrl+Z` / `Ctrl+Shift+Z` / `Ctrl+Y` | Hoàn tác / Làm lại trong PDF Studio |
| `Ctrl+L` | Mở / quay lại từ Nhật ký hoạt động |
| `Ctrl+Q` | Dừng toàn bộ tác vụ và thoát hẳn |
