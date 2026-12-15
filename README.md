# Bot cảnh báo thị trường (crypto futures + chứng khoán VN)

Chạy hoàn toàn miễn phí trên GitHub Actions, gửi kết quả qua Telegram.

## Bot làm gì

| Khi nào | Việc gì |
|---|---|
| Mỗi 15 phút | Quét top 30 hợp đồng perpetual (OKX). Báo khi giá biến động mạnh (mặc định ±3,5%/1h hoặc ±7%/4h), kèm volume, RSI, funding. Quét RSS tin tức, báo tin có từ khóa nóng (hack, SEC, lãi suất, đình chỉ, khởi tố...). |
| 08:00 hằng ngày (giờ VN) | Tổng kết crypto futures khung 4H: ứng viên thiên hướng LONG / SHORT, mức vô hiệu kịch bản, rủi ro đòn bẩy. |
| 15:30 thứ 2-6 | Tổng kết cổ phiếu VN (30 mã trong watchlist): mã đáng theo dõi, mã yếu, VN-Index. |

AI (Gemini, miễn phí) là **tùy chọn**: chỉ dùng để viết vài câu nhận định. Không có key thì bot vẫn chạy bình thường.

> Đây là bộ lọc kỹ thuật tự động, không phải lời khuyên đầu tư. Futures dùng đòn bẩy rất dễ mất hết vốn.

## Cài đặt (khoảng 15 phút)

### 1. Tạo bot Telegram mới (riêng, không dính dự án cũ)
1. Chat với **@BotFather** -> `/newbot` -> đặt tên, username kết thúc bằng `bot`.
2. Lưu **token** (dạng `123456:ABC...`).
3. Mở bot vừa tạo, bấm **Start** và nhắn "hi".
4. Mở trình duyệt: `https://api.telegram.org/bot<TOKEN>/getUpdates` (thay `<TOKEN>`), tìm `"chat":{"id":...}`. Đó là **chat_id**.

### 2. Tạo repo GitHub
1. Tạo repo mới, chọn **Public** (Public thì Actions miễn phí không giới hạn phút; Private chỉ có 2.000 phút/tháng, chạy 15 phút/lần sẽ không đủ).
2. Đưa toàn bộ file trong thư mục này lên repo, **giữ nguyên cấu trúc** (đặc biệt `.github/workflows/`).
   - Cách dễ: giải nén zip, vào repo -> **Add file -> Upload files**, kéo cả thư mục vào.
   - Hoặc dùng git: `git init`, `git add .`, `git commit`, `git push`.

### 3. Thêm Secrets
Repo -> **Settings -> Secrets and variables -> Actions -> New repository secret**:

- `TELEGRAM_BOT_TOKEN`: token ở bước 1
- `TELEGRAM_CHAT_ID`: chat_id ở bước 1
- `GEMINI_API_KEY` (tùy chọn): lấy miễn phí tại https://aistudio.google.com/apikey

**Không bao giờ ghi token vào code**, vì repo public.

### 4. Cho phép workflow ghi state
Repo -> **Settings -> Actions -> General -> Workflow permissions** -> chọn **Read and write permissions** -> Save.

### 5. Chạy thử
Tab **Actions** -> chọn **Canh bao moi 15 phut** -> **Run workflow** -> mode `test`.
Nếu Telegram nhận được tin "Bot hoạt động", xong. Sau đó thử `crypto-daily` và `stock-daily` (trong workflow **Tong ket hang ngay**) để xem tin tổng kết.

## Tùy chỉnh (`config.json`)

- `crypto.move_pct_1h`: ngưỡng cảnh báo biến động 1h (%). Tăng lên nếu thấy nhiều tin rác.
- `crypto.top_n`: số coin quét (theo thanh khoản).
- `cooldown_hours`: một coin không bị báo lặp cùng chiều trong khoảng này.
- `stocks.watchlist`: danh sách mã cổ phiếu, sửa tùy ý.
- `news.keywords`, `news.feeds`: từ khóa nóng và nguồn RSS.

## Lưu ý quan trọng

- GitHub Actions có độ trễ vài phút, đôi khi cron bị trễ lúc cao điểm. Không phải realtime từng giây.
- Phần cổ phiếu VN dùng thư viện `vnstock`, nguồn dữ liệu có thể đổi hoặc chặn IP của GitHub. Nếu tin tổng kết báo "không lấy được dữ liệu", hãy xem log ở tab Actions và đổi `stocks.sources` (ví dụ chỉ để `["TCBS"]`).
- Nguồn crypto là OKX (Binance chặn IP của GitHub nên không dùng được).
- GitHub có thể tự tắt workflow theo lịch nếu repo không có hoạt động 60 ngày. Nếu bot im lặng, vào tab Actions bấm bật lại.
- Hãy ghi lại các cảnh báo/ứng viên và kết quả thực tế vài tuần trước khi tin vào bất kỳ tín hiệu nào.
