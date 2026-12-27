# Hybrid CAPTCHA — Architecture

## 1. Phạm vi

**Hybrid CAPTCHA = Hybrid Slider + Adaptive PoW + Rate Limiting.**

Website demo gồm một server, một database và hai giao diện: Demo Login và Admin. Phục vụ sinh, xác minh, điều chỉnh độ khó và kiểm thử CAPTCHA; không triển khai hệ thống đăng nhập thật.

## 2. Infrastructure

| Thành phần | Công nghệ / Cấu hình |
|---|---|
| Architecture | Modular Monolith, same-origin |
| Backend | Python 3.12 + FastAPI |
| Web Server | Uvicorn |
| Frontend | HTML, CSS, JavaScript thuần; Canvas API |
| PoW Runtime | Web Worker + Argon2id WASM local |
| Image Processing | Pillow |
| Database | SQLite (WAL mode) |
| Environment | Python `venv` |
| Network | Localhost + LAN (`0.0.0.0:8000`) |

- `config.py` / `.env`: định nghĩa thông số hạ tầng và toàn bộ thông số chi tiết của từng preset (Slider, PoW, Rate Limit, TTL, Retry, v.v.).
- SQLite lưu chế độ quản trị (`Easy`, `Medium`, `Hard` hoặc `Adaptive`). Mức thực tế của từng phiên được xác định riêng khi gọi `init`.
- `/admin` chỉ cho phép chỉnh mức độ khó; không cung cấp trường chỉnh thông số riêng lẻ hoặc bật/tắt từng cơ chế.
- Không sử dụng Docker, CORS trong mô hình same-origin, AI Generator, Mouse Tracking hoặc Browser Fingerprinting.
- Runtime chạy offline; ảnh và Argon2id WASM được lưu local, không tải từ CDN trong quá trình xác minh.

## 3. Routing & Widget

### 3.1. Web Pages

| Method | Route | Chức năng |
|---|---|---|
| GET | `/` | Demo Login |
| GET | `/admin` | Chọn độ khó và xem thống kê |
| GET | `/docs` | Swagger API |

### 3.2. API Contract

**Quy ước đã chốt.** API dùng JSON cho nội dung yêu cầu và phản hồi. Pydantic kiểm tra cấu trúc và kiểu dữ liệu. Các phản hồi lỗi dùng chung một cấu trúc, không trả stack trace cho client.

| HTTP | Ý nghĩa |
|---|---|
| 200 | Xử lý yêu cầu thành công |
| 400 | Yêu cầu không hợp lệ |
| 401 | Chưa xác thực quản trị viên |
| 403 | Không có quyền truy cập |
| 404 | Không tìm thấy tài nguyên |
| 422 | Sai cấu trúc hoặc kiểu dữ liệu |
| 429 | Vượt hạn mức |
| 500 | Lỗi nội bộ máy chủ |

Các trường trong bảng dưới đây mô tả dữ liệu chính của từng API. Kết quả xác minh CAPTCHA nằm trong trường `verified`.

| Method | Endpoint | Input | Output |
|---|---|---|---|
| POST | `/captcha/init` | Session cookie | `challenge_id, bg_image, piece_image, y, width, height, expires_at, pow{salt, difficulty, mem_kb, time_cost}` hoặc `429 {retry_after}` |
| POST | `/captcha/verify` | `challenge_id, x, pow_nonce` | `{verified:true, token, expires_in}` hoặc `{verified:false, reason, attempts_left}` |
| POST | `/submit` | Form fields + `captcha_token` | `{ok:true}` hoặc `400 {reason}` |
| GET | `/admin/config` | — | Preset hiện hành và danh sách preset hỗ trợ |
| PUT | `/admin/config` | `preset`: Easy / Medium / Hard / Adaptive | Chế độ đã lưu |
| GET | `/admin/stats` | — | Thống kê và sự kiện gần nhất |

### 3.3. Widget

File: `/static/captcha.js`

```html
<div class="captcha-widget"></div>
```

| Function | Trách nhiệm |
|---|---|
| `render()` | Hiển thị widget, chưa sinh challenge |
| `execute()` | Khởi tạo challenge |
| `reset()` | Xóa token khỏi widget và gọi `init` để hủy challenge cũ, thu hồi token liên quan và lấy đề mới |
| `getResponse()` | Lấy token xác minh |
| `remove()` | Hủy widget |

### 3.4. Verification Flow

Sơ đồ: [pipeline.svg](docs/pipeline.svg).

```text
Render widget → Execute → Init → Chọn mức → Rate Limiting
                              ↓
                       Generate challenge
                              ↓
                       Slider + PoW (parallel)
                              ↓
                            Verify
                              ↓
                           Token
                              ↓
                     Submit → Consume token → Result
```

- Vượt rate limit: trả cooldown; người dùng thử lại sau khi hết thời gian chờ.
- `/submit` kiểm tra và tiêu thụ token dùng một lần bằng thao tác nguyên tử.

### 3.5. Verification Logic — Đã chốt

Khi nhận `POST /captcha/verify`, server kiểm tra theo thứ tự sau.

1. Từ chối nếu phiên không hợp lệ hoặc challenge không tồn tại, đã đóng hay thuộc phiên khác.
2. Nếu challenge hết hạn hoặc hết lượt, widget gọi lại `/captcha/init` để lấy đề mới.
3. Kiểm tra PoW trước, sau đó đối chiếu vị trí Slider với sai số cho phép.
4. Nếu cả hai đều đạt, đóng challenge, đặt `fail_streak = 0` và cấp token.

Mỗi lần sai PoW hoặc Slider ở bước 3 tăng `attempts` và `fail_streak` đúng một lần. Nếu còn lượt và còn hạn, tính lại PoW khi sai PoW hoặc kéo lại Slider và giữ PoW hợp lệ khi sai Slider. Nếu hết lượt hoặc hết hạn, quay lại bước khởi tạo.

### 3.6. Token Lifecycle — Đã chốt

- Sau khi xác minh thành công, server tạo opaque token bằng `secrets.token_urlsafe(32)`, lưu vào SQLite và gắn với `session_id` cùng `challenge_id`.
- Token có hiệu lực từ lúc cấp (`active`). TTL theo mục 5, tính riêng với thời hạn challenge.
- `POST /submit` chỉ chấp nhận token còn hạn, đúng phiên và đang hoạt động. Server kiểm tra và chuyển token sang `consumed` trong một thao tác nguyên tử. Chỉ một lần gửi được chấp nhận.
- Khi widget reset, server thu hồi token đang hoạt động của challenge cũ (`revoked`). Token quá hạn được coi là `expired` ngay cả khi chưa dọn dữ liệu.
- Token không hợp lệ, đã dùng, bị thu hồi hoặc hết hạn đều yêu cầu xác minh lại.

## 4. CAPTCHA Engine

### 4.1. Hybrid Slider

| Phương pháp | Cơ chế |
|---|---|
| Dataset-based | Chọn ảnh từ `dataset/`, random crop + resize `360 × 200 px` |
| Random-based | Ngẫu nhiên vị trí, kích thước và hình dạng mảnh ghép |
| Procedural | Tạo Bézier mask cho mảnh ghép và vùng khuyết |
| Distortion-based | Noise Injection, Gaussian Blur, Decoy Gap |

Quality Control: kiểm tra tính hợp lệ và độ rõ ràng trước khi phát hành thử thách.

#### 4.1.1. Puzzle Geometry — Đã chốt

- Sinh động mảnh ghép Jigsaw bằng Bézier Curve; các cạnh có thể lồi, lõm hoặc phẳng.
- Ngẫu nhiên hình dạng, kích thước theo preset và vị trí trong vùng ảnh hợp lệ.
- Dùng chung mask cho mảnh ghép và vùng khuyết; mảnh ghép là PNG nền trong suốt.
- Kéo theo trục X, cố định trục Y. Chỉ có một vùng ghép đúng, mảnh ghép không vượt ra ngoài ảnh.

#### 4.1.2. Position Tolerance — Đã chốt

Không yêu cầu trùng khớp tuyệt đối. Server xác minh theo điều kiện:

$$
|x_{\text{submitted}}-x_{\text{target}}|\leq \varepsilon
$$

- Sai số theo preset Easy / Medium / Hard: ±8 / ±5 / ±3 px; giá trị chi tiết được định nghĩa trong `config.py` / `.env`.
- Quy đổi tọa độ tương tác của client về kích thước ảnh gốc 360 × 200 px.
- Snap-to-fit chỉ thực hiện sau khi xác minh thành công.

#### 4.1.3. Image Distortion — Đã chốt

- Noise Injection: 0% / 3% / 6%.
- Gaussian Blur: 0 / 0.5 / 1.
- Decoy Gap: 0 / 1 / 2 vùng khuyết giả.
- Cả ba kỹ thuật sử dụng cấu hình Easy / Medium / Hard tại mục 5; thông số chi tiết chỉ được sửa trong `config.py` / `.env`.

Các giá trị là cấu hình khởi điểm. Hiệu quả bảo vệ và khả dụng cần được kiểm chứng qua thực nghiệm.

#### 4.1.4. Quality Control — Đã chốt

| Kiểm tra | Điều kiện |
|---|---|
| Image Quality | Ảnh rõ nét, đủ chi tiết |
| Boundary Check | Mảnh ghép nằm hoàn toàn trong ảnh |
| Overlap Check | Các vùng khuyết không chồng lấn |
| Solvability | Chỉ có một vị trí ghép đúng, không gây mơ hồ |
| Failure Handling | Sinh lại tối đa 3 lần; nếu vẫn không đạt, trả lỗi |

Không sử dụng AI để kiểm tra chất lượng.

### 4.2. Adaptive Proof-of-Work

- Thuật toán: Argon2id; server sử dụng `argon2-cffi`, client sử dụng WASM local trong `/static/`.
- Tham số đã chọn: bộ nhớ 1 MB, `t=1`, `p=1`; nonce thỏa điều kiện `k` bit 0 đầu.
- Web Worker xử lý PoW song song với Slider.

#### 4.2.1. Adaptive Difficulty — Đã chốt

- Trong chế độ `Adaptive`, phiên mới chưa có lịch sử bắt đầu ở Easy. Hệ thống đánh giá riêng từng phiên theo ba tín hiệu: Request Frequency (tần suất `init`), Failure Streak (số lần xác minh thất bại liên tiếp) và Cooldown History (lịch sử vượt hạn mức).
- Trước khi sinh đề, `Adaptive` chọn Easy, Medium hoặc Hard cho từng phiên dựa trên ba tín hiệu trên. Mức đã chọn quyết định đồng thời Slider, PoW và Rate Limit (gồm cooldown) theo mục 5. Ba chế độ cố định sử dụng trực tiếp mức Admin chọn.
- Áp dụng cho lần `init` mới, giữ nguyên challenge đang giải. Khi chuyển mức, giữ lịch sử `init` trong cửa sổ 60 giây và so với hạn mức mới. Nếu đã đạt giới hạn, trả `429` trước khi sinh đề.
- Các ngưỡng nằm trong `config.py` / `.env`. Admin chỉ chọn chế độ.
- Không sử dụng Browser Fingerprinting hoặc Behavioral Analysis.
#### 4.2.2. Adaptive Risk Scoring — Đã chốt

Mỗi lần `init`, máy chủ tính lại điểm rủi ro của client trước khi kiểm tra hạn mức và sinh đề. Tổng điểm từ 0 đến 100 bằng tổng ba điểm thành phần.

| Tín hiệu | Điểm tối đa |
|---|---:|
| Request Frequency | 40 |
| Failure Streak | 35 |
| Cooldown History | 25 |

| Điểm rủi ro | Preset |
|---|---|
| 0 đến dưới 30 | Easy |
| 30 đến dưới 70 | Medium |
| 70 đến 100 | Hard |

Điểm giảm dần khi hoạt động trở lại bình thường. Đổi mức không xóa lịch sử. Trọng số và ngưỡng nằm trong `config.py`. Đây là các giá trị khởi điểm, cần kiểm chứng qua thực nghiệm.

### 4.3. Rate Limiting

Giới hạn tần suất `init` theo phiên, trả về `429` và `retry_after` khi vượt ngưỡng. Cooldown và giới hạn lấy theo preset hiện hành; thông số chi tiết nằm trong `config.py` / `.env`.

**Định danh phiên — Đã chốt cho bản demo**

**Lý do thiết kế.** Website demo không có tài khoản đăng nhập thật. Server cần một định danh chung để liên kết các lần gọi `init`, `verify` và `submit` trong cùng phiên. Nhờ đó, server có thể tính điểm Adaptive, áp dụng hạn mức và kiểm tra challenge hoặc token có thuộc phiên đang gửi yêu cầu hay không.

Cookie có chữ ký giúp server phát hiện khi client tự sửa `session_id`. Phạm vi demo chỉ yêu cầu minh họa cách quản lý theo phiên nên không cần thu thập thêm thông tin nhận diện thiết bị.

- Server cấp cookie `HttpOnly` chứa `session_id` có chữ ký và kiểm tra chữ ký trước khi dùng ID. Cookie thiếu hoặc không hợp lệ sẽ dẫn đến việc cấp phiên mới.
- SQLite lưu lịch sử `init` trong cửa sổ trượt 60 giây, số lần xác minh thất bại và lịch sử cooldown theo `session_id`. Server tự tính điểm Adaptive. Không dùng bộ đếm IP hoặc nhận diện thiết bị.
- **Giới hạn:** Khi tạo phiên mới, người dùng có lịch sử và hạn mức mới ngay cả trên cùng thiết bị.

## 5. Difficulty Presets

| Tham số | Easy | Medium | Hard |
|---|---:|---:|---:|
| Image Size | 360 × 200 | 360 × 200 | 360 × 200 |
| Puzzle Size | 64 px | 54 px | 44 px |
| Noise | 0% | 3% | 6% |
| Blur | 0 | 0.5 | 1 |
| Decoy Count | 0 | 1 | 2 |
| Position Tolerance | ±8 px | ±5 px | ±3 px |
| Challenge TTL | 120s | 90s | 60s |
| Max Attempts | 5 | 3 | 2 |
| PoW `k_base` | 6 bit | 7 bit | 8 bit |
| PoW `k_max` | 9 bit | 10 bit | 11 bit |
| Init Limit | 15/phút | 10/phút | 6/phút |
| Cooldown | 60s | 120s | 240s |
| Token TTL | 300s | 300s | 180s |

Các giá trị trên được định nghĩa trong `config.py` / `.env`. Admin chỉ chọn preset và không sửa trực tiếp các thông số. Đây là cấu hình khởi điểm, chưa được benchmark; đặc biệt cần kiểm tra độ khó PoW trên thiết bị thực tế.

## 6. Storage

### 6.1. SQLite Schema — Đã chốt 5 bảng

Ứng dụng dùng trực tiếp `sqlite3`, không dùng ORM. Cookie có chữ ký cung cấp `session_id`, không cần bảng `sessions` riêng.

| Table | Fields |
|---|---|
| `challenges` | id, session_id, target_x, tolerance, pow_salt, pow_difficulty, pow_mem_kb, attempts, max_attempts, status, expires_at, created_at |
| `tokens` | token, session_id, challenge_id, status (active / consumed / revoked), expires_at, created_at |
| `rate_limit_state` | session_id, init_timestamps, fail_streak, cooldown_until, cooldown_timestamps, adaptive_score |
| `app_config` | key, value, updated_at (lưu chế độ Admin chọn) |
| `events` | id, event_type, success, pow_ms, total_ms, created_at |

Mỗi phiên có một dòng trong `rate_limit_state`. Hai danh sách timestamp JSON lưu các lượt `init` trong 60 giây và các lần bắt đầu cooldown trong 30 phút. Server loại các mốc ngoài cửa sổ khi tính lại điểm và cập nhật trạng thái trong cùng giao dịch. `adaptive_score` lưu điểm gần nhất.

### 6.2. Dataset

- Thư mục: `dataset/`.
- Hiện có 200 ảnh JPG local; giữ nguyên dữ liệu trong `dataset/`.
- Nguồn đã chốt: [Landscape Pictures — arnaud58 (Kaggle)](https://www.kaggle.com/datasets/arnaud58/landscape-pictures).
- Kiểm tra chất lượng ảnh và giấy phép sử dụng trước khi đưa vào demo.

### 6.3. Data Retention & Lazy Cleanup — Đã chốt

| Dữ liệu | Thời gian lưu mặc định |
|---|---|
| Challenge | 10 phút sau khi đóng hoặc hết hạn |
| Token | 10 phút sau khi dùng, thu hồi hoặc hết hạn |
| Lịch sử yêu cầu dùng cho Rate Limiting | 60 giây từ mỗi yêu cầu |
| Lịch sử cooldown | 30 phút từ mỗi lần áp dụng cooldown |
| Event logs | 7 ngày từ khi ghi nhận |
| Cấu hình Admin | Lưu lâu dài, không tự động xóa |

Khi có request, server kiểm tra đã đến kỳ dọn dữ liệu chưa và xóa các bản ghi quá hạn nếu cần. Không chạy worker riêng. Khi không có request, dữ liệu có thể còn trên đĩa nhưng không được tính ngoài cửa sổ hiệu lực. Các khoảng thời gian cấu hình trong `config.py` hoặc `.env`.

## 7. Demo UI

| Trang | Thành phần |
|---|---|
| `/` | Form username + password, CAPTCHA widget, nút Login và kết quả demo |
| `/admin` | Chọn Easy / Medium / Hard / Adaptive và xem thống kê, không chỉnh tham số riêng lẻ |

- Không xác thực tài khoản thật và không lưu mật khẩu.
- Thống kê: tổng lượt init, tỷ lệ đạt/trượt, lượt 429, latency trung bình và sự kiện gần nhất.

### 7.1. Admin Access — Đã chốt

Trang `/admin` và các API quản trị yêu cầu xác thực bằng PIN. Server đọc `ADMIN_PIN` từ `.env` cục bộ. Không ghi mã PIN vào tài liệu hoặc mã nguồn.

### 7.2. Admin Session — Đã chốt

- Phiên quản trị có thời hạn 30 phút, sử dụng cookie có chữ ký và thuộc tính `HttpOnly`.
- Sau 5 lần nhập sai PIN từ cùng một địa chỉ, tạm dừng đăng nhập quản trị của địa chỉ đó trong 5 phút.
- Khi đăng xuất, server hủy phiên quản trị.

## 8. Testing — Kiểm thử toàn bộ tổ hợp khả thi

**Mục tiêu:** chạy mọi tổ hợp có thể xảy ra trong mô hình kiểm thử đã định nghĩa. Sinh tích Descartes các giá trị đầu vào và trạng thái liên quan cho từng quyết định, sau đó kiểm tra cả các tổ hợp liên module trong luồng end-to-end. Chỉ loại tổ hợp không thể đạt tới theo đặc tả và ghi rõ lý do. Đầu vào sai mà API có thể nhận vẫn phải có ca kiểm thử với kết quả từ chối dự kiến.

| Phạm vi | Các chiều cần kết hợp |
|---|---|
| Sinh Slider | Từng ảnh trong dataset × preset thực tế × dạng cạnh × vùng đặt × kết quả kiểm tra chất lượng, kể cả sinh lại và hết số lần sinh |
| Adaptive | Chế độ Admin × mức tần suất × chuỗi thất bại × lịch sử cooldown × mức trước đó. Kiểm tra điểm 0, 29, 30, 69, 70 và 100 |
| Rate Limiting | Mức hiệu lực × số lượt trong cửa sổ 60 giây × trạng thái cooldown × chuyển mức, giữ lịch sử phiên |
| Verify | Phiên × trạng thái challenge × TTL × lượt còn lại × kết quả PoW × sai số Slider theo cả hai hướng |
| Submit | Phiên × trạng thái token × thời hạn × gửi đơn hoặc đồng thời. Một token chỉ cho phép tối đa một lần thành công |
| Admin và lưu trữ | Trạng thái đăng nhập × chế độ × thao tác được phép × trạng thái dữ liệu trước và sau dọn dẹp |
| Trình duyệt và hiệu năng | Môi trường kết nối × thiết bị × trình duyệt × phương thức nhập được hỗ trợ × chế độ. Ghi thời gian sinh, tính PoW và xác minh |

### 8.1. Quy tắc sinh ca kiểm thử

- Liệt kê toàn bộ giá trị rời rạc trong miền đã chốt. Với thời gian, nhiễu và dữ liệu ngẫu nhiên, xác định lớp tương đương, giá trị biên và seed tái lập. Kiểm tra ngay dưới, đúng và ngay trên mỗi ngưỡng.
- Bao phủ mọi chuyển trạng thái khả thi. Với vòng lặp, kiểm tra từ 0 đến giới hạn đã quy định và lần vượt giới hạn. Đặt giới hạn độ dài rõ ràng cho chuỗi không có điểm dừng tự nhiên.
- Kiểm tra từ lúc mở widget đến khi gửi form, gồm retry, reset, hết hạn, đổi preset, cooldown và tiếp tục sau thời gian chờ. Đối chiếu cả phản hồi lẫn thay đổi trạng thái SQLite.
- Dự kiến dùng pytest tham số hóa và đồng hồ giả lập cho backend. Ghi riêng kết quả trên trình duyệt và thiết bị thực.

### 8.2. Tiêu chí hoàn thành

Mỗi ca có ID, đầu vào, trạng thái ban đầu, kết quả kỳ vọng và kết quả thực tế. Báo cáo số tổ hợp khả thi, số đã chạy, đạt, lỗi, bị chặn và lý do loại trừ. Chỉ xác nhận hoàn thành khi 100% tổ hợp khả thi trong phạm vi đã chốt được chạy và đạt. Ca chưa chạy hoặc bị chặn vẫn tính vào mẫu số.

## 9. Quyết định thiết kế bổ sung (D1–D5 — Đã chốt)

Các điểm mở trước đây đã được chốt theo D1–D5 để đồng bộ với kế hoạch triển khai:

- **D1 — Tính điểm trước `init`:** Dùng đồng hồ server; chỉ đếm các lượt `init` được chấp nhận trong `(now - 60s, now]`. Điểm thành phần: tần suất `init` (`0–3 → 0`, `4–6 → 10`, `7–9 → 30`, `>=10 → 40`), chuỗi sai chưa giải đúng (`0 → 0`, `1–2 → 10`, `3–4 → 20`, `>=5 → 35`), số lần bắt đầu cooldown trong 30 phút (`0 → 0`, `1 → 10`, `2 → 15`, `>=3 → 25`). Chuỗi sai reset khi giải đúng hoặc sau 5 phút kể từ lần sai cuối. Không tính `429` là lượt `init` được phép; thời gian chờ làm tròn lên theo giây; hết cooldown tính lại điểm và kiểm tra lại quota.
- **D2 — Độ khó & chọn `k`:** Chế độ cố định dùng `k_base`. Chế độ `Adaptive` phân mức theo điểm (`Easy: 0–29`, `Medium: 30–69`, `Hard: 70–100`) và chọn `k = min(k_max, k_base + floor((score - lower_bound) / 10))` với `lower_bound` lần lượt là `0`, `30`, `70`.
- **D3 — Hợp đồng API & kiểu dữ liệu:** Timestamp UTC tính theo giây (`now >= expires_at` là hết hạn). `id`, `token`, `salt`, `nonce` là chuỗi; `x` là số hữu hạn theo tọa độ ảnh gốc; kích thước, lượt, thời gian còn lại và tham số PoW là số nguyên; `verified` và `ok` là boolean; ảnh là data URL. Lỗi HTTP trả `{"reason": "...", "retry_after": ...}` (`retry_after` chỉ có khi `429`). `POST /captcha/verify` sai lời giải hợp lệ trả `200` với `verified=false`, `reason` (`retry_slider` / `retry_pow` / `reset`) và `attempts_left`; thành công trả thêm `snap_x`. Bổ sung `POST /admin/session` (`pin` chuỗi → `ok=true` / `401` / `429`) và `DELETE /admin/session` (`ok=true`). Từ chối trường dư thừa không khai báo bằng `422`.
- **D4 — Lưu trạng thái & dọn dẹp SQLite:** Bổ sung `closed_at` cho `challenges` và `tokens`, `last_failure_at` cho `rate_limit_state`, `token_ttl_sec` và `preset` cho `challenges`. Trạng thái challenge gồm `pending`, `verified`, `exhausted`, `expired`, `invalidated`. Dùng `UNIQUE` cho `tokens.challenge_id` và không đặt khóa ngoại giữa `tokens` và `challenges` để hai bảng giữ TTL lưu trữ độc lập (`600s` sau khi đóng hoặc `expires_at` nếu tự hết hạn). Lần `init` mới hủy đề/token đang hoạt động trước đó của cùng phiên, kể cả khi bị `429`.
- **D5 — Trạng thái quản trị:** Trong mô hình một tiến trình, lưu phiên Admin và bộ đếm sai PIN trong bộ nhớ server, tách cookie Admin khỏi cookie phiên widget. `ADMIN_PIN` đọc từ `.env` (dùng PIN thử nghiệm riêng khi test); chế độ đang chọn lưu trong SQLite để giữ qua restart.
- **Miền kiểm thử & hiệu năng:** Miền tổ hợp, giới hạn chuỗi sự kiện, danh sách thiết bị/trình duyệt và phương pháp đo được định nghĩa cụ thể trong kế hoạch triển khai (§6–§7).

## 10. Cấu trúc thư mục hiện tại

```text
hybrid_captcha/
├── server.py            # Chạy API server (cổng 8000)
├── client.py            # Chạy giao diện (cổng 3000)
├── config.toml          # Mọi thông số không bí mật
├── .env                 # PIN và khóa bí mật, không commit
├── app/
│   ├── main.py          # Khởi tạo ứng dụng, middleware
│   ├── config.py        # Đọc config.toml và .env
│   ├── database.py      # SQLite
│   ├── logs.py          # Log ra console
│   ├── middleware.py    # Cookie phiên có chữ ký
│   ├── pages.py         # Dựng trang HTML
│   ├── security.py      # Header, origin, phiên đăng nhập
│   ├── engines/         # slider, pow, adaptive, ratelimit, verification
│   ├── routers/         # captcha, pages, admin
│   ├── static/          # CSS, JS, ảnh, thư viện offline
│   └── templates/       # layout và các trang
├── dataset/             # 200 ảnh JPG
├── docs/
└── tests/
```
