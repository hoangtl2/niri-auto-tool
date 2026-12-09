# Niri Auto Tool (Vesktop Auto Chat + Focused Auto Click)

Ứng dụng desktop giao diện **GTK4 + Libadwaita + WebKitGTK 6.0** dành riêng cho **Fedora Linux + Niri (Wayland)**:

1. **Auto Chat (Vesktop CDP — chạy ngầm không cần focus)**
   - Kết nối trực tiếp vào Vesktop (Flatpak `dev.vencord.Vesktop`) qua Chrome DevTools Protocol (`--remote-debugging-port=9222`).
   - Gửi tin nhắn **tiếng Việt có dấu** thẳng vào ô chat của kênh đang mở mà **không chiếm chuột, không đổi focus Niri**.
   - Hỗ trợ chu kỳ tùy chỉnh (mặc định `15s ± 2s`), gửi tuần tự hoặc ngẫu nhiên, giới hạn số tin, và nút **Gửi thử 1 tin**.

2. **Auto Click (khi đang focus)**
   - Dùng `ydotool` (hoặc `dotool`) tạo click chuột ảo ở vị trí con trỏ hiện tại.
   - Hỗ trợ chuột trái/phải/giữa, chỉnh tốc độ (ms), độ lệch ngẫu nhiên, đếm ngược trước khi chạy để bạn kịp chuyển cửa sổ.

---

## Cài đặt trên Fedora + Niri

Cần Python 3.14, PyGObject, GTK4, Libadwaita, WebKitGTK 6.0 và websockets của hệ thống.
Nếu thiếu, cài trước bằng `sudo dnf install python3 python3-gobject gtk4 libadwaita webkitgtk6.0 python3-websockets`.

```bash
./install.sh
~/.local/bin/niri-auto-tool
```

Trình cài đặt chạy ngoại tuyến, không cần pip. Mở **Niri Auto Tool** từ Fuzzel,
Rofi, Wofi hoặc GNOME. Chạy lại `./install.sh` để cập nhật.
`./uninstall.sh` gỡ ứng dụng và giữ cấu hình. Khi phát triển, dùng `python3 main.py`.

## Điều khiển từ Niri và Waybar

Thêm `~/.local/bin` vào PATH của phiên Niri hoặc dùng đường dẫn tuyệt đối do
trình cài đặt in ra. Thêm các phím sau vào `~/.config/niri/config.kdl` (gộp vào
khối `binds` nếu đã có).

```kdl
binds {
    Mod+Shift+F8 { spawn "niri-auto-tool" "--toggle-chat"; }
    Mod+Shift+F9 { spawn "niri-auto-tool" "--toggle-click"; }
    Mod+Shift+F10 { spawn "niri-auto-tool" "--stop-all"; }
}
```

Mở ứng dụng trước khi bật/tắt chat, click hoặc dừng cả hai. Chạy lại
`niri-auto-tool` để hiện cửa sổ. Xem trạng thái bằng `niri-auto-tool --status`.
IPC dùng `$XDG_RUNTIME_DIR/niri-auto-tool.sock`, dự phòng `/tmp/niri-auto-tool-<uid>.sock`.
Khi ứng dụng đóng, trạng thái vẫn trả về Idle và mã thoát 0.

Thêm `custom/niri-auto` vào danh sách module Waybar và khai báo trong cấu hình JSONC.

```jsonc
"custom/niri-auto": {
    "exec": "niri-auto-tool --status --json",
    "return-type": "json",
    "interval": 2,
    "on-click": "niri-auto-tool --stop-all"
}
```

## Cấu hình và mẫu tin nhắn

Ứng dụng chuyển cấu hình cũ sang preset `Default` khi lưu lần tiếp theo.
Chọn preset ở đầu cửa sổ. Menu bên cạnh cho phép nhân bản, đổi tên hoặc xóa.
Khi chuyển preset, ứng dụng lưu cả hai tab. Dừng các tác vụ trước khi đổi preset.
Bấm vào biến dưới ô soạn tin để chèn tại con trỏ và xem trước dòng đầu.

**Ctrl+1** và **Ctrl+2** chuyển tab, **Ctrl+Enter** bật/tắt tác vụ hiện tại,
**Ctrl+L** mở nhật ký. Bật **Chạy ngầm khi đóng cửa sổ** trên thanh trên cùng để ẩn
cửa sổ khi tác vụ đang chạy. Mở ứng dụng lần nữa để hiện lại hoặc dùng
**Ctrl+Q** để dừng và thoát hẳn. Ứng dụng gửi thông báo khi tự dừng hoặc
khi gửi lỗi ba lần liên tiếp.

Mỗi tab có thời gian tự dừng riêng
(`max_duration_min`, tính cả đếm ngược, 0 nghĩa là không giới hạn).
Thao tác đang thực hiện có thể hoàn tất trước khi dừng.

Ví dụ `Xin chào {rand:bạn|mọi người}! #{count} — {date} {time} {rand:🌞|🌙}`.
Số thứ tự bắt đầu từ 1, ngày theo YYYY-MM-DD, giờ địa phương theo HH:MM:SS.
Mỗi nhóm ngẫu nhiên được chọn riêng. Nếu Vesktop tải lại, ứng dụng ghi số lần
lỗi liên tiếp và thử lại ở chu kỳ tiếp theo.

## Hướng dẫn dùng Auto Chat với Vesktop (Flatpak)

1. Bấm **Khởi động lại & Kết nối CDP**. Nếu CDP đã sẵn sàng, ứng dụng dùng lại kết nối. Nếu chưa, thao tác này đóng rồi mở lại Vesktop, có thể ngắt cuộc gọi hoặc làm mất nội dung chưa lưu.
2. Để kiểm tra mà không khởi động lại, bấm **Kiểm tra kết nối**. Dùng cổng mặc định 9222 hoặc chỉnh cổng trong thẻ Vesktop CDP.
3. Mở kênh cần gửi, kiểm tra tên kênh rồi bấm **Gửi thử 1 tin** trước khi bật Auto Chat. Chỉ dùng CDP trên máy cục bộ và không chia sẻ cổng gỡ lỗi.
4. Chọn một trong năm giao diện ở thanh trên cùng. **Glass** dùng nền trong suốt, **Solid** dùng nền đặc. Cấu hình được lưu khi thay đổi.

## Cài đặt Auto Click trên Fedora

Máy chưa có `ydotool` thì chạy 1 lần:

```bash
bash scripts/setup-autoclick.sh
```

Sau đó bấm **Kiểm tra lại** trong tab **Auto Click (Focus)** của app.

## Kịch bản Auto Chat

Mỗi hồ sơ có thể chứa nhiều kịch bản. Cấu hình cũ tự chuyển thành kịch bản đầu tiên.
Chọn **Thêm kịch bản** hoặc **Nhân bản**, nhập tin nhắn rồi đặt chu kỳ, độ lệch,
thứ tự và giới hạn riêng. **Gửi thử** chỉ gửi dòng đầu tiên có nội dung của kịch bản đó.
Khi chạy, ứng dụng bỏ qua kịch bản tắt hoặc trống. Mỗi kịch bản đếm từ 1.
Các lượt đầu cách nhau khoảng 0,5 giây, các lần gửi nối tiếp cách nhau ít nhất
0,35 giây. Hẹn giờ tự dừng áp dụng cho toàn bộ Auto Chat. Giá trị 0 là không giới hạn.

## Tải Drive (Ctrl+3)

Tính năng này dùng Playwright, Chromium của Playwright và Pillow. Nếu đã có các
thư viện nhưng thiếu trình duyệt, chạy `python3 -m playwright install chromium`.
Các tab khác vẫn hoạt động khi thiếu những thành phần này.

Dán liên kết hoặc ID của tài liệu bạn được phép tải, chọn thư mục và chất lượng
rồi bấm **Tải PDF** hoặc **Ctrl+Enter**. Ứng dụng dùng phiên trình duyệt mới,
không đăng nhập Google. PDF được ghép từ ảnh xem trước nên không giữ lớp văn bản
hay liên kết của bản gốc. Tài liệu dài ở chế độ 2x có thể dùng nhiều bộ nhớ.
Tệp trùng tên được thêm số thứ tự. Danh sách gần đây lưu tối đa 10 mục trên máy.
**Hủy** chỉ dừng tải. `--stop-all` dừng cả Auto Chat, Auto Click và tải Drive.

## PDF Studio (Ctrl+4)

PDF Studio xử lý tệp cục bộ bằng Pillow, Poppler và Ghostscript. Trên Fedora,
nếu thiếu công cụ, dùng `sudo dnf install python3-pillow poppler-utils ghostscript`.

- Kéo PDF, PNG, JPG, WebP hoặc BMP vào cửa sổ hoặc bấm **Thêm PDF / Ảnh**.
  Trong **Tải Drive**, nút **Sửa / Nén PDF** thêm tài liệu vừa tải vào cùng không gian làm việc.
- Kéo trang để đổi thứ tự hoặc dùng các nút mũi tên. Có thể xoay, nhân bản và xóa từng trang.
  Tích chọn trang để tách thành tệp mới. Khi không chọn trang nào, ứng dụng xuất tất cả.
- **Xuất PDF** (Ctrl+Enter) giữ nguyên nội dung trang PDF khi không nén. Ảnh có thể giữ
  kích thước gốc hoặc đặt trên giấy A4 có lề. Các mức nén Ghostscript có thể giảm chất
  lượng ảnh và không đảm bảo kích thước tệp nhỏ hơn.
- **Xuất thành Ảnh** tạo thư mục riêng với các tệp `page-001.png` hoặc `page-001.jpg`.
  DPI áp dụng khi kết xuất trang PDF. Ảnh đầu vào giữ độ phân giải gốc.

Giữ các tệp nguồn tại chỗ đến khi xuất xong. Bố cục trang chỉ tồn tại trong phiên làm
việc hiện tại. Tệp và thư mục trùng tên được thêm số thứ tự, không ghi đè bản cũ.
