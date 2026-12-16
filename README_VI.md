# MBBank API Token Gateway

Repo này là bản web/API tiếng Việt để deploy lên GitHub/Vercel và gọi các API đọc dữ liệu MBBank bằng token.

> Lưu ý: đây là thư viện/API không chính thức. Chỉ dùng với tài khoản của chính bạn. Không commit mật khẩu, token thật, hoặc secret lên GitHub.

## Bản này giữ lại gì?

- Tạo token từ tài khoản/mật khẩu MB.
- Đăng nhập bằng Telegram Login Widget/API để lưu token theo từng Telegram ID.
- Lưu danh sách phiên/token vào MongoDB.
- Gọi API bằng token qua URL, ví dụ `GET /api/balance?token=...`.
- Lấy số dư, thông tin người dùng, lịch sử giao dịch, thẻ, tiết kiệm, khoản vay, ngân hàng, người thụ hưởng, tra tên tài khoản.
- UI nền tối để đăng nhập Telegram, nhập tài khoản/mật khẩu, chọn ngân hàng MB, tạo token và lưu token lên MongoDB.

## Bản này đã bỏ gì?

- Không còn giao diện chuyển tiền.
- Không còn QR/OTP/Digital OTP.
- Không còn webhook poller chạy nền 5 giây.
- Không còn giao diện test API.
- `/api/test`, `/api/auth/telegram/qr/*`, `/api/transfer` và `/api/webhook-poller/*` trả lỗi `EndpointDisabled`.
- OCR captcha chỉ nạp model khi cần; client MB được giữ tạm trong bộ nhớ warm instance để giảm đăng nhập/giải captcha lặp lại.
- Lịch sử giao dịch cache MongoDB và dùng chung giữa `/historyapimbb/<token>` với `/api/transaction-history`.

Vercel là serverless nên không phù hợp để chạy poller nền liên tục. Nếu cần webhook thật theo thời gian, cần worker/VPS riêng.
Cache client chỉ có tác dụng khi Vercel tái sử dụng warm instance; instance cold start vẫn phải đăng nhập lại. Cache lịch sử mặc định 15 giây, có thể đổi qua `MBBANK_HISTORY_CACHE_SECONDS` (0–300 giây). Tăng TTL giảm số lần gọi MB/CPU nhưng làm chậm thời điểm thấy giao dịch mới.

## Chạy local

```bash
cd /Users/hoangngocnguyen/Documents/Codex/2026-06-02/thedtvn-mbbank-git-https-github-com/work/MBBank
.venv/bin/python web_test/server.py --host 127.0.0.1 --port 8000
```

Mở:

```text
http://127.0.0.1:8000/
```

## Biến môi trường cần đặt khi deploy

```text
MBBANK_TOKEN_SECRET=mot-chuoi-bi-mat-that-dai
MONGO_URI=mongodb+srv://user:password@cluster.example.mongodb.net/?appName=Cluster0
MONGO_DB_NAME=mbbank_gateway
TELEGRAM_BOT_TOKEN=token-tu-BotFather
```

Token được mã hóa bằng secret này. Nếu đổi `MBBANK_TOKEN_SECRET`, toàn bộ token cũ sẽ hết dùng được.

Tùy chọn thêm lớp khóa API cho server:

```text
MBBANK_WEB_API_KEY=mot-api-key-rieng
```

Tùy chọn nếu muốn nhập sẵn username bot thay vì để server tự gọi Telegram `getMe`:

```text
TELEGRAM_BOT_USERNAME=username_bot_khong_co_@
```

Nếu chưa đặt `TELEGRAM_BOT_TOKEN`, web không xác thực được payload Telegram và không lưu được token vào MongoDB.

Nếu đặt `MBBANK_WEB_API_KEY`, mọi request `/api/*` phải gửi header:

```text
X-API-Key: <api-key>
```

## Tạo token

Đăng nhập Telegram bằng Telegram Login Widget trên giao diện web. Widget gửi payload đã ký về:

```bash
curl -X POST https://YOUR_PROJECT.vercel.app/api/auth/telegram \
  -H 'Content-Type: application/json' \
  -d '{
    "id": "123456789",
    "first_name": "Telegram",
    "username": "telegram_username",
    "auth_date": "1780000000",
    "hash": "telegram_signature_hash"
  }'
```

Khi payload hợp lệ, response trả `data.token`. Token này là Telegram session, dùng trong header `Authorization`.

```bash
curl -X POST https://YOUR_PROJECT.vercel.app/api/session \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer TELEGRAM_SESSION_TOKEN' \
  -d '{
    "mode": "real",
    "bank": "MB",
    "username": "TEN_DANG_NHAP_MB",
    "password": "MAT_KHAU_MB",
    "ttl_days": 30,
    "validate": true
  }'
```

Response trả về `data.token`. Token này chứa thông tin đăng nhập đã mã hóa và có hạn dùng.

Lấy lại các token đã lưu trong MongoDB:

```bash
curl https://YOUR_PROJECT.vercel.app/api/sessions \
  -H 'Authorization: Bearer TELEGRAM_SESSION_TOKEN'
```

## Gọi API bằng token

```bash
curl 'https://YOUR_PROJECT.vercel.app/api/balance?token=TOKEN'
```

Lịch sử giao dịch:

```bash
curl 'https://YOUR_PROJECT.vercel.app/api/transaction-history?token=TOKEN&accountNo=741399999&days=7'
```

Tra tên tài khoản:

```bash
curl 'https://YOUR_PROJECT.vercel.app/api/account-name?token=TOKEN&accountNo=1122334455&bankCode=MB&debitAccount=741399999'
```

Bạn cũng có thể gửi token bằng header:

```text
X-MBBank-Token: TOKEN
```

Hoặc bằng body JSON:

```json
{
  "token": "TOKEN"
}
```

## Các endpoint

| Method | Đường dẫn | Chức năng |
| --- | --- | --- |
| GET | `/api/health` | Kiểm tra server |
| GET | `/api/auth/config` | Kiểm tra cấu hình Telegram API |
| POST | `/api/auth/telegram` | Đăng nhập Telegram payload chính thức có chữ ký |
| GET/POST | `/api/auth/me` | Kiểm tra phiên Telegram |
| POST | `/api/auth/logout` | Đăng xuất Telegram |
| GET/POST | `/api/sessions` | Lấy danh sách token đã lưu trong MongoDB |
| POST | `/api/session` | Tạo token |
| POST | `/api/session/revoke` | Thu hồi token đã lưu |
| GET/POST | `/api/session/info` | Xem thông tin token |
| GET/POST | `/api/balance` | Lấy số dư |
| GET/POST | `/api/userinfo` | Lấy thông tin người dùng |
| GET/POST | `/api/transaction-history` | Lấy lịch sử giao dịch |
| GET/POST | `/api/cards` | Lấy danh sách thẻ |
| GET/POST | `/api/savings` | Lấy danh sách tiết kiệm |
| GET/POST | `/api/loans` | Lấy danh sách khoản vay |
| GET/POST | `/api/banks` | Lấy danh sách ngân hàng |
| GET/POST | `/api/beneficiaries` | Lấy người thụ hưởng đã lưu |
| GET/POST | `/api/account-name` | Tra tên tài khoản nhận |

## JSON mẫu

Tạo token:

```json
{
  "ok": true,
  "mode": "real",
  "action": "session.create",
  "data": {
    "token": "gAAAA...",
    "token_type": "MBBANK_SESSION_TOKEN",
    "session": {
      "mode": "real",
      "bank": "MB",
      "username_masked": "09******51",
      "expires_at": "2026-07-23T10:00:00+07:00"
    }
  }
}
```

Gọi số dư:

```json
{
  "ok": true,
  "mode": "real",
  "action": "balance",
  "data": {},
  "meta": {
    "endpoint": "/api/balance",
    "token_used": true
  }
}
```

Lỗi đăng nhập:

```json
{
  "ok": false,
  "mode": "real",
  "action": "balance",
  "error": {
    "type": "MBBankAPIError",
    "code": "GW18",
    "message": "Customer is invalid",
    "message_vi": "MB tra ve GW18 o buoc dang nhap..."
  }
}
```

## Deploy GitHub/Vercel

1. Push repo lên GitHub.
2. Import repo vào Vercel.
3. Vào Vercel Project Settings -> Environment Variables.
4. Thêm `MBBANK_TOKEN_SECRET`, `MONGO_URI`, `MONGO_DB_NAME`.
5. Deploy.

Xem thêm [VERCEL_DEPLOY.md](VERCEL_DEPLOY.md).
