# Deploy lên Vercel

Bản này phù hợp với Vercel vì chỉ chạy request/response:

- `POST /api/auth/telegram` đăng nhập bằng payload Telegram chính thức có chữ ký.
- `POST /api/session` tạo token.
- `GET /api/sessions` lấy token đã lưu trong MongoDB.
- `GET /api/balance?token=...`
- `GET /api/transaction-history?token=...`
- Các API đọc dữ liệu khác.

Không chạy poller nền 5 giây trên Vercel.

## Chuẩn bị GitHub

```bash
git add .
git commit -m "Add MBBank token API gateway"
git push origin main
```

## Import vào Vercel

1. Vào Vercel -> Add New Project.
2. Chọn repo GitHub.
3. Framework Preset: Other.
4. Deploy.

## Environment Variables

Bắt buộc:

```text
MBBANK_TOKEN_SECRET=mot-chuoi-bi-mat-that-dai-khong-commit
MONGO_URI=mongodb+srv://user:password@cluster.example.mongodb.net/?appName=Cluster0
MONGO_DB_NAME=mbbank_gateway
TELEGRAM_BOT_TOKEN=token-tu-BotFather
```

Tạo nhanh secret:

```bash
python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(48))
PY
```

Tùy chọn:

```text
MBBANK_WEB_API_KEY=api-key-rieng-de-khoa-server
TELEGRAM_BOT_USERNAME=username_bot_neu_muon_khai_bao_san
```

Nếu đặt `MBBANK_WEB_API_KEY`, frontend và curl phải gửi header:

```text
X-API-Key: <api-key>
```

## Test sau deploy

Health:

```bash
curl https://YOUR_PROJECT.vercel.app/api/health
```

Đăng nhập Telegram:

```bash
curl -s -X POST https://YOUR_PROJECT.vercel.app/api/auth/telegram \
  -H 'Content-Type: application/json' \
  -d '{
    "id": "123456789",
    "first_name": "Telegram",
    "username": "telegram_username",
    "auth_date": "1780000000",
    "hash": "telegram_signature_hash"
  }'
```

Trên web, Telegram Login Widget tự gửi payload này. Lấy `data.token` làm `TELEGRAM_SESSION_TOKEN`, sau đó tạo token MBBank:

```bash
curl -X POST https://YOUR_PROJECT.vercel.app/api/session \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TELEGRAM_SESSION_TOKEN" \
  -d '{
    "mode": "real",
    "bank": "MB",
    "username": "TEN_DANG_NHAP_MB",
    "password": "MAT_KHAU_MB",
    "ttl_days": 30,
    "validate": true
  }'
```

Lấy lại token đã lưu:

```bash
curl https://YOUR_PROJECT.vercel.app/api/sessions \
  -H "Authorization: Bearer $TELEGRAM_SESSION_TOKEN"
```

Gọi số dư:

```bash
curl 'https://YOUR_PROJECT.vercel.app/api/balance?token=TOKEN'
```

Gọi lịch sử:

```bash
curl 'https://YOUR_PROJECT.vercel.app/api/transaction-history?token=TOKEN&accountNo=SO_TAI_KHOAN&days=7'
```

## Bảo mật

- Không đưa `MBBANK_TOKEN_SECRET`, `MBBANK_WEB_API_KEY`, token thật, tài khoản, mật khẩu lên GitHub.
- Không đưa `MONGO_URI` thật lên GitHub. File `.env` local đã được `.gitignore`.
- Token là bí mật. Ai có token đều có thể gọi API đọc dữ liệu cho đến khi hết hạn.
- Muốn vô hiệu hóa toàn bộ token cũ: đổi `MBBANK_TOKEN_SECRET` và redeploy.
- Nếu dùng `MBBANK_WEB_API_KEY`, không nhập API key vào code; chỉ nhập trên web UI hoặc gửi header khi gọi API.
