# Niri Auto Tool (Vesktop Auto Chat + Focused Auto Click)

Ứng dụng desktop giao diện **GTK4 + Libadwaita** dành riêng cho **Fedora Linux + Niri (Wayland)**:

1. **Auto Chat (Vesktop CDP — chạy ngầm không cần focus)**
   - Kết nối trực tiếp vào Vesktop (Flatpak `dev.vencord.Vesktop`) qua Chrome DevTools Protocol (`--remote-debugging-port=9222`).
   - Gửi tin nhắn **tiếng Việt có dấu** thẳng vào ô chat của kênh đang mở mà **không chiếm chuột, không đổi focus Niri**.
   - Hỗ trợ chu kỳ tùy chỉnh (mặc định `15s ± 2s`), gửi tuần tự hoặc ngẫu nhiên, giới hạn số tin, và nút **Gửi thử 1 tin**.

2. **Auto Click (khi đang focus)**
   - Dùng `ydotool` (hoặc `dotool`) tạo click chuột ảo ở vị trí con trỏ hiện tại.
   - Hỗ trợ chuột trái/phải/giữa, chỉnh tốc độ (ms), độ lệch ngẫu nhiên, đếm ngược trước khi chạy để bạn kịp chuyển cửa sổ.

---

## Cách chạy

```bash
python3 main.py
```

## Hướng dẫn dùng Auto Chat với Vesktop (Flatpak)

1. Nếu Vesktop đang mở bình thường, hãy **thoát hẳn (Quit)** (không chỉ thu nhỏ xuống khay hệ thống).
2. Bấm nút **Mở Vesktop (CDP)** ngay trong app (hoặc chạy `./scripts/launch-vesktop-cdp.sh`).
3. Vào kênh Discord bạn muốn chat trong Vesktop, sau đó bạn có thể đẩy Vesktop sang workspace khác trên Niri.
4. Trong **Niri Auto Tool**, bấm **Kiểm tra** -> thấy tên kênh hiện lên là kết nối thành công -> nhập danh sách câu chat -> bấm **Gửi thử 1 tin** hoặc **Bắt đầu Auto Chat**.

## Cài đặt Auto Click trên Fedora

Máy chưa có `ydotool` thì chạy 1 lần:

```bash
bash scripts/setup-autoclick.sh
```

Sau đó bấm **Kiểm tra lại** trong tab **Auto Click (Focus)** của app.
