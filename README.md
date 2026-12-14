<div align="center">
  <img src="assets/dev.local.NiriAutoTool.png" width="84" alt="Niri Auto Tool" />
  <h1>Niri Auto Tool</h1>
  <p>
    <strong>Bộ công cụ desktop gọn nhẹ cho Fedora Linux + Niri (Wayland)</strong><br />
    Auto Chat trên Vesktop · Auto Click · Tải PDF Drive · PDF Studio · Local Drop · Media Studio · Screen OCR · Kho Clipboard · Niri Hub · Quy trình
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
| `Ctrl+5` | **Local Drop v3** | Truyền tệp gốc và ghi chú hai chiều qua mã QR trên Wi-Fi hoặc hotspot, không cần Internet. Có ảnh thu nhỏ, đồng bộ clipboard một chạm và mở tệp nhận trong PDF Studio. Hỗ trợ mã PIN và phê duyệt thiết bị trên Wi-Fi công cộng. |
| `Ctrl+6` | **Image / Media Studio** | Nén và chuyển đổi hàng loạt ảnh PNG, JPG, WebP, AVIF, đổi kích thước và xóa EXIF. Cắt và nén video, âm thanh bằng `ffmpeg`. Chuyển kết quả sang Local Drop hoặc PDF Studio bằng một thao tác. |
| `Ctrl+7` | **Screen OCR & Quick Snip** | Chụp vùng hoặc toàn màn hình trên Wayland bằng `grim` và `slurp`, hoặc lấy ảnh từ clipboard. Nhận dạng tiếng Việt và tiếng Anh bằng `tesseract`, tự đảo ngược ảnh nền tối trước khi nhận dạng, hỗ trợ nhận dạng lại (Re-OCR), lịch sử và chuyển kết quả sang Local Drop, Media Studio hoặc PDF Studio. |
| `Ctrl+8` | **Clipboard Vault & Snippets** | Lưu lịch sử clipboard cục bộ quyền `0600`, chống trùng lặp, ghim mục quan trọng, lọc khóa bí mật/token, tìm kiếm tiếng Việt không dấu, snippet động (`{date}`, `{time}`, `{year}`, `{weekday}`), theo dõi clipboard Wayland (`wl-paste --watch`) và đẩy nhanh sang Local Drop. |
| `Ctrl+9` | **Niri Workspace & Window Hub** | Ảnh chụp nhanh Workspace / Cửa sổ / Màn hình từ Niri IPC, lọc theo tên ứng dụng hoặc tiêu đề, chuyển/đặt tên workspace, Focus / Float / Move / Close cửa sổ, chạy thao tác Niri an toàn (`toggle-overview`, `center-column`, `maximize-column`, `fullscreen-window`) và lưu **Macro Niri** nhanh (chuyển workspace hoặc focus/mở ứng dụng). |
| `Ctrl+0` | **Quy trình** | Sắp xếp các bước, lưu mẫu và chạy tác vụ PDF, video hoặc OCR vào Vault. |

---

## Điểm nhấn thiết kế & hiệu năng

- **Liquid Glass UI** với Dock v2 trượt mượt & hiệu ứng mờ mép cuộn, **Command Palette** (`Ctrl+K`), 5 bảng màu tối ưu tương phản (kể cả **Matcha Light** & dialog backdrop), chế độ **Glass / Matte**, CSS layout containment, hồ sơ và song ngữ **VI / EN**.
- **Nhẹ RAM & khởi động nhanh** nhờ trì hoãn nạp các thư viện nặng (`PIL`, `playwright`, `websockets`, `zipfile`) tới khi dùng, giải phóng tức thì bộ đệm ảnh Pillow qua `contextlib.closing`, thumbnail PDF Studio / OCR lưu trên đĩa qua `niri-thumb://`, cập nhật & diff DOM theo từng vùng trên tab đang mở, tạm ngưng poll nền rảnh rỗi và tạm ngưng hiệu ứng khi mất focus. Khi bật **Chạy ngầm**, WebKit ngủ đông sau 1, 3 hoặc 7 phút mất focus tùy chế độ hoặc khi đóng về nền, còn tác vụ nền vẫn chạy.
- **Chuẩn hệ sinh thái Wayland & An toàn cục bộ:** Lưu cấu hình nguyên tử chuẩn quyền `0600`, thông báo trực tiếp qua `org.freedesktop.Notifications` (tương thích `inir-shell`, `mako`, `dunst`, `swaync`) và điều khiển không cần mở cửa sổ qua Unix socket IPC.

---

## Chọn hiệu năng v2.1

Mở menu hồ sơ cạnh tên preset, chọn chế độ và số worker xử lý nặng. Giữ **Tự động** nếu chưa biết chọn mức nào.

| Chế độ | Worker tự động | Ngủ khi mất focus và bật chạy ngầm | Khi nên dùng |
|---|---:|---:|---|
| Eco | 1 | 1 phút | Ưu tiên RAM, giảm hoạt ảnh, chấp nhận chờ xử lý ảnh lâu hơn |
| Balanced | 2 | 3 phút | Mặc định cho cả cấu hình cũ, dùng hằng ngày |
| Performance | 4 | 7 phút | Xử lý nhiều ảnh khi còn đủ RAM |

Bạn có thể chọn 1, 2 hoặc 4 worker. Ứng dụng vẫn giới hạn theo CPU và bộ nhớ khả dụng. Tác vụ đang chạy được tiếp tục. Thay đổi giới hạn có thể áp dụng từ lô kế tiếp. **Thoát hẳn bằng Ctrl+Q và mở lại** để đổi bộ dựng hình khi chuyển vào hoặc ra khỏi Eco. Đóng về nền vẫn giữ tiến trình.

Trên Weston, Eco dùng 209 MiB PSS lúc rảnh so với 465 MiB ở bản gốc. PDF và Media theo lô mất khoảng 3,4 lần thời gian gốc. Performance xử lý gần tốc độ gốc và dùng nhiều RAM hơn. Xem [bảng đo và cách tái lập](PERFORMANCE.md#final-paired-comparison-14-december-2026) để chọn theo nhu cầu.

### Khắc phục và quay lại bản trước

- Nếu màn hình trống hoặc vẽ chậm, thoát hẳn rồi thử `NIRI_AUTO_RENDERER=system niri-auto-tool` hoặc `NIRI_AUTO_RENDERER=low-memory niri-auto-tool`. Kiểm tra biến `GSK_RENDERER` nếu lựa chọn không có tác dụng. Dùng nút đặt lại trong menu để về Balanced và worker tự động.
- Nếu xuất ảnh chậm, kiểm tra giới hạn worker và bộ nhớ trống. Khi cửa sổ chưa ngủ, kiểm tra dữ liệu chưa thể phục hồi như mật khẩu PDF.
- Trước khi đổi phiên bản, thoát hẳn và sao lưu riêng thư mục `~/.config/niri-auto-tool`. Giữ kín bản sao vì có thể chứa dữ liệu cá nhân. Để quay về bản gốc từ kho có lịch sử Git, chạy các lệnh dưới đây. Bản cũ có thể bỏ qua thiết lập mới khi lưu lại.

```bash
backup_build=$(mktemp -d)
git archive 637169ee47dff11a13d6de8377a40f1ee6c595da | tar -x -C "$backup_build"
bash "$backup_build/install.sh"
```

## Cài đặt nhanh

Bản 2.1 không thêm gói chạy ứng dụng. Khi nâng cấp, thoát hẳn rồi chạy lại trình cài đặt từ nhánh đã chọn. Chỉ cần psutil, Weston và D-Bus cho bộ đo đầy đủ, cùng Node.js cho kiểm thử JavaScript.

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

# Xử lý ảnh, PDF và tải Drive
sudo dnf install python3-pillow poppler-utils ghostscript
python3 -m playwright install chromium

# Image / Media Studio (AVIF, video và âm thanh)
sudo dnf install ffmpeg

# Screen OCR & Quick Snip
sudo dnf install tesseract tesseract-langpack-vie grim slurp wl-clipboard
```

</details>

---

## Tích hợp Niri & Waybar

CLI hỗ trợ điều khiển trực tiếp từ phím tắt hệ thống: `--toggle-chat`, `--toggle-click`, `--toggle-drop`, `--ocr-snip`, `--share-drop <PATH...>`, `--stop-all`, `--status --json`.

```kdl
// ~/.config/niri/config.kdl
binds {
    Mod+Shift+F8  { spawn "niri-auto-tool" "--toggle-chat"; }
    Mod+Shift+F9  { spawn "niri-auto-tool" "--toggle-click"; }
    Mod+Shift+D   { spawn "niri-auto-tool" "--toggle-drop"; }
    Mod+Shift+O   { spawn "niri-auto-tool" "--ocr-snip"; }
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
| `Ctrl+1` – `Ctrl+9` | Chuyển tab theo thứ tự Auto Chat, Auto Click, Tải Drive, PDF Studio, Local Drop, Media Studio, Screen OCR, Clipboard Vault, Niri Hub |
| `Ctrl+K` | Mở / đóng Command Palette. Dùng `↑` / `↓` để chọn lệnh, `Enter` để chạy, `Esc` để đóng |
| `/` / `Esc` | Tập trung nhanh ô tìm kiếm / chọn dải trang trên tab hiện tại (`Vault`, `Niri Hub`, `Logs`, `PDF Studio`); nhấn `Esc` trong ô tìm kiếm để xóa bộ lọc hoặc rời ô |
| `Ctrl+Enter` | Tùy tab, bật/tắt Auto Chat, Auto Click hoặc Local Drop (hoặc gửi ghi chú / lưu snippet khi đang nhập), tải hàng đợi Drive, xuất PDF, chạy/hủy tác vụ Media Studio, chụp vùng/hủy Screen OCR, lưu clipboard vào Vault, hoặc làm mới Niri Hub |
| `Space` / Nhấp đúp | Mở nhanh **Quick Preview Lightbox** trong PDF Studio (`←/→`, `L/R`, `S`, `Del`, `Esc`) |
| `Ctrl+A` / `Delete` | Chọn hoặc bỏ chọn tất cả trang, và xóa các trang đang chọn trong **PDF Studio** |
| `Ctrl+Z` / `Ctrl+Shift+Z` / `Ctrl+Y` | Hoàn tác / Làm lại trong PDF Studio |
| `Ctrl+L` | Mở / quay lại từ Nhật ký hoạt động |
| `Ctrl+Q` | Dừng toàn bộ tác vụ và thoát hẳn |

### Auto Chat v3

- Trong **Lịch gửi**, để trống giờ bắt đầu để chạy ngay hoặc chọn ngày giờ địa phương rồi bấm **Bắt đầu**. Giữ ứng dụng chạy. Giờ kết thúc vẫn có hiệu lực khi tạm dừng. Hẹn giờ chỉ áp dụng cho lần chạy từ giao diện, không lưu vào hồ sơ và không áp dụng cho lệnh IPC.
- Mặc định các kịch bản chạy song song. Khi bật **Chạy tuần tự**, đặt giới hạn số tin cho mọi kịch bản đang bật trừ kịch bản cuối. Kéo nút ⠿ hoặc dùng ↑ ↓ để đổi thứ tự.
- **Kiểm tra & xem trước** mô phỏng tối đa 10 tin từ đầu phiên, không kết nối Discord. Thời gian thực tế phụ thuộc độ lệch, kết nối và khóa kênh. Xem số tin đã gửi, số kịch bản hoàn tất và lỗi gửi trên thanh Lịch gửi.
- Trong **Thư viện mẫu & JSON**, chọn kịch bản nguồn và đặt tên để lưu nội dung vào hồ sơ hiện tại. Thêm từ mẫu tạo một kịch bản mới đang tắt.
- **Xuất JSON** tạo văn bản để sao chép. Dán văn bản rồi bấm **Nhập thêm** để thêm các kịch bản ở trạng thái tắt. Định dạng auto-chat/1 chỉ chứa kịch bản, không chứa cổng CDP, khóa kênh, Stop Guard hay lịch hẹn. Giới hạn nhập 1 MiB và tối đa 200 kịch bản sau nhập. Kiểm tra nội dung trước khi bật.

### v2.2

Local Drop chia tệp lớn hơn 4 MiB thành các phần 4 MiB, kiểm SHA-256 từng phần. Giữ trang mở và cùng phiên máy chủ để tạm dừng hoặc tiếp tục sau lỗi. Tệp tạm hết hạn sau một giờ không hoạt động khi có lượt gửi tiếp theo, hoặc khi tắt máy chủ. Cần hệ thống tệp hỗ trợ hard link. Dùng Wi-Fi tin cậy vì HTTP không mã hóa.

Vault chuyển lịch sử và snippet sang vault.sqlite3 quyền 0600, giữ vault.json cũ làm bản sao chưa mã hóa. Bản cũ không nhận các thay đổi mới. Có tạm ngừng theo dõi 5/15/30 phút, ghép mục theo thứ tự chọn, lọc liên kết và màu, tự dọn mục không ghim theo ngày. Mặc định không tự dọn.

### v2.3

Ctrl+L hiển thị các tác vụ đang chạy, chuyển đến công cụ hoặc dừng từng tác vụ. Dừng Local Drop ngắt mọi kết nối của phiên. Sau sự cố, chọn mở lại tệp nguồn PDF và Media hoặc bỏ qua. Danh sách đường dẫn được ghi vào ~/.local/state/niri-auto-tool/unfinished.json với quyền 0600 và xóa khi thoát bình thường. Khôi phục không giữ bố cục trang, mật khẩu hay tiến độ xuất và không chạy lại tự động hóa.

### v2.4

PDF Studio có thể chọn trang nghi trắng hoặc trùng theo ảnh thu nhỏ. Kiểm tra lại trước khi xóa. Bật OCR tiếng Việt, Anh hoặc cả hai để xuất PDF tìm kiếm được. Tùy chọn này raster hóa trang, cần Poppler, Tesseract và gói ngôn ngữ tương ứng. Tắt OCR nếu cần giữ đồ họa vector.

Media Studio hỗ trợ MP4 bằng CPU, Auto, NVENC, QSV và VA-API. Auto mã hóa thử một khung hình rồi dự phòng CPU khi GPU lỗi. Mục tiêu MiB là ước tính bitrate một lượt và có thể tạo tệp lớn hơn bản gốc. Chọn 0 để dùng mức chất lượng. GPU thật chưa được xác minh trên môi trường headless.

### v2.5

Mở Quy trình bằng Ctrl+0. Chọn tệp, kéo thả hoặc nhập danh sách từ Local Drop và Media. Sắp xếp tệp và bước bằng kéo thả hoặc nút mũi tên. Lưu tối đa 32 mẫu theo tên, chỉ gồm loại bước. Các mẫu không chứa đường dẫn hay lệnh shell. Chọn Chạy để bắt đầu và Hủy để dừng. Có thể theo dõi bằng Ctrl+L.

- Quét tài liệu dùng ảnh hoặc PDF và tạo PDF OCR trong thư mục của PDF Studio.
- Chụp và lưu chữ cần danh sách đầu vào trống, dùng grim và slurp. Nếu đã có ảnh, bỏ bước chụp. Văn bản được lọc theo thiết lập Vault.
- Nén video nhận một video và xuất MP4 cao tối đa 1080 px vào thư mục Media, tắt sao chép metadata toàn cục và chương. Không tự động gửi tệp ra mạng.

Thử nghiệm riêng với Weston bằng `python3 scripts/check_ui.py --workflow --renderer low-memory --out /tmp/niri-workflow-test` với thư mục kết quả chưa tồn tại.
