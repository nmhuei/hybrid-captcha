# Hybrid CAPTCHA · Nhóm G5

## Cài đặt

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
```

## Cấu hình

`.env` chứa thông tin bí mật, không commit:

| Biến | Ý nghĩa |
|---|---|
| `ADMIN_PIN` | PIN vào trang `/admin`, nên từ 6 ký tự |
| `SESSION_SECRET` | Khóa ký cookie phiên, chuỗi ngẫu nhiên |
| `ADMIN_SESSION_SECRET` | Khóa ký cookie admin, khác khóa trên |

Tạo khóa: `python3 -c "import secrets; print(secrets.token_hex(32))"`

Các thông số còn lại (cổng, độ khó, giới hạn, thời hạn) nằm trong `config.toml`.

## Chạy

```bash
# Terminal 1: server
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# Terminal 2: client
.venv/bin/python client.py
```

Mở http://localhost:3000, trang quản trị ở http://localhost:3000/admin.
