# WebSec: Group Project

**Hybrid CAPTCHA · Nhóm G5** — Bản demo kết hợp ghép hình, bằng chứng công việc (PoW) và giới hạn tần suất theo phiên. Trong lúc người dùng kéo mảnh ghép, trình duyệt tìm nghiệm PoW.

[Báo cáo PDF](docs/report.pdf) · [Hướng dẫn chi tiết](docs/GUIDE.md) · [Kết quả kiểm thử](docs/EVIDENCE_SUMMARY.md)

## Chạy thử

Từ thư mục dự án, tạo môi trường Python 3.12 và cài đặt thư viện.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
```

Trong `.env`, đặt `ADMIN_PIN` và hai khóa ngẫu nhiên riêng biệt cho `SESSION_SECRET` và `ADMIN_SESSION_SECRET`. Khởi chạy riêng **Server** (cổng `8000`) và **Client** (cổng `3000`) trên hai terminal:

```bash
# Terminal 1 — Khởi động Server (Backend API)
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# Terminal 2 — Khởi động Client (Frontend giao diện)
.venv/bin/python client.py
```

Mở [trang đăng nhập](http://localhost:3000/) để thử CAPTCHA hoặc [trang quản trị](http://localhost:3000/admin) để đổi độ khó (tài liệu API tại `http://localhost:8000/docs`). Các thông số nằm trong [config.toml](config.toml).

## Phạm vi đánh giá

Bộ kiểm thử tự động ghi nhận 3178 / 3178 trường hợp đạt. Khả năng tiếp cận (R10) mới đáp ứng một phần vì người dùng vẫn cần nhìn thấy ảnh để ghép đúng vị trí.
