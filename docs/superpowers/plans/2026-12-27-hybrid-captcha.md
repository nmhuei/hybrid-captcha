# Hybrid CAPTCHA Implementation Plan

> **For implementation:** Dùng `superpowers:executing-plans` nếu triển khai trong một phiên làm việc. Nếu chia người thực hiện thì có thể dùng `superpowers:subagent-driven-development`. Thực hiện theo task và đánh dấu checkbox (`- [ ]`) sau khi có kết quả kiểm thử. Đây là bản kế hoạch sẵn sàng triển khai; không cần một lượt duyệt riêng cho D1–D5.

**Goal:** Xây dựng website cho phép người dùng tạo, giải và kiểm thử Hybrid CAPTCHA, kèm bằng chứng đối chiếu với bài tìm hiểu.

**Architecture:** Một ứng dụng FastAPI phục vụ widget, form Demo Login và Admin cùng origin. Server quyết định độ khó, giữ đáp án và chấm cả Slider lẫn PoW. Trình duyệt chạy Web Worker song song với thao tác kéo.

**Tech Stack:** Python 3.12, venv, FastAPI, Uvicorn, Pydantic, SQLite WAL qua sqlite3, Pillow, argon2-cffi, JavaScript thuần, Canvas, Argon2id WASM local. Công cụ test gồm pytest, httpx và Playwright.

**Spec:** [ARCHITECTURE.md](../../../ARCHITECTURE.md) · [report.md](../../../../oh_my_report/report.md) · [pipeline.svg](../../pipeline.svg). Đường dẫn tương đối tính từ docs/superpowers/plans/. Khi đọc bản tải riêng, mở hai thư mục hybrid_captcha/ và oh_my_report/ cùng cấp.

## Global Constraints

- Đề bài yêu cầu tổng quan, nghiên cứu phương pháp sinh và website tích hợp tạo lẫn kiểm thử. Phần triển khai tập trung vào một Hybrid Slider.
- Một tiến trình Uvicorn tại `0.0.0.0:8000`, phục vụ localhost và LAN tin cậy. Không Docker, ORM, CORS khác origin, CDN lúc chạy, AI, theo dõi chuột, fingerprinting hoặc bộ đếm IP.
- Chỉ tạo đề sau thao tác chủ động. Widget dùng `POST /captcha/init` và `POST /captcha/verify`. Form dùng `POST /submit`. Các trường và mã HTTP theo §3.2 của đặc tả.
- Session cookie có chữ ký, HttpOnly. Phiên mới có lịch sử mới. Demo không xác thực tài khoản thật, không lưu mật khẩu hay ghi PIN vào mã, log, tài liệu hoặc kết quả test.
- Admin chỉ chọn Easy / Medium / Hard / Adaptive và xem thống kê. Tham số chi tiết ở config.py hoặc .env. Không yêu cầu Live Logs hay polling.
- Nguồn duy nhất cho giá trị preset là §5 của đặc tả. Lưu cấu hình áp dụng lúc cấp đề để thay đổi sau đó không làm đổi cách chấm.
- SQLite giữ đúng 5 bảng của §6.1. Áp dụng thời gian lưu tại §6.3. Hết hiệu lực và xóa vật lý là hai thời điểm riêng.
- Tất cả checkbox dưới đây là việc chưa thực hiện. D1–D5 cụ thể hóa các điểm còn mở tại §9 của đặc tả và là mặc định triển khai của plan. Nếu phát hiện mâu thuẫn với yêu cầu đã chốt, giữ yêu cầu đó, ghi rõ thay đổi trong plan, cập nhật test liên quan và chạy hồi quy. Không tự mở rộng phạm vi demo.

## Review Focus

1. **RF1 · T07** — Thu nhỏ ảnh trên điện thoại vẫn chấm đúng biên ±ε. Không làm tròn sớm theo pixel màn hình.
2. **RF2 · T05** — Đổi mức giữa phiên giữ bộ đếm và không gia hạn cooldown mỗi lần bấm lại.
3. **RF3 · T07** — Reset khi Worker đang chạy không cho kết quả cũ ghi đè widget mới.
4. **RF4 · T06** — Hai lần submit đồng thời chỉ có một kết quả thành công.
5. **RF5 · T02** — Cleanup độc lập theo TTL lưu giữ, xóa challenge không làm mất token của challenge đó khi token còn hiệu lực hoặc còn trong thời gian lưu.

---

## 1. Điều kiện cần và đủ

| Mốc | Điều kiện cần | Đủ để nghiệm thu mốc khi |
|---|---|---|
| Bắt đầu build | Đọc đặc tả và dùng các quyết định D1–D5 ở mục 3 | Chạy được Python 3.12 trong venv, bộ test dùng DB tạm, có ảnh mẫu và dependency cục bộ để kiểm tra tích hợp |
| Đáp ứng đề bài | Report có tổng quan và phương pháp sinh. Website có tạo và chấm thử thách thật | Người chấm tự bấm tạo đề, thử sai, thử đúng, đổi đề, gửi form và xem được kết quả. Có thể lặp lại theo README, kèm minh chứng liên hệ report |
| Đạt kiến trúc đã chọn | Hoàn thành T01–T09, có manifest được khóa phiên bản và kiểm tra nhất quán | T10 chạy đủ ca tự động khả thi, không có fail hoặc not-run. T11 thực hiện các ca thiết bị thật, hoàn thành toàn bộ manifest, tái hiện trên localhost và LAN, không còn ca fail, blocked hoặc not-run |
| Tuyên bố hiệu quả | Có số liệu thực nghiệm tương ứng, mẫu và điều kiện đo công khai | Chỉ kết luận trong phạm vi số liệu. Không suy ra khả năng phân biệt người/máy, hiệu quả kinh tế hay tuân thủ WCAG từ việc demo chạy được |

Đây là tiêu chí nghiệm thu đề xuất của nhóm, không phải thang điểm chính thức của giảng viên.

**Kiểm kê trước build.** Thư mục hiện có đặc tả, sơ đồ, cấu hình và 200 JPG. Đã giải mã được 200/200 ảnh, không ảnh nào nhỏ hơn 360 × 200. Chưa xác nhận quyền phân phối, độ rõ nghĩa hoặc tính duy nhất của từng vị trí ghép. Máy có Python 3.12.13, lệnh python3 mặc định là 3.14.10. Chưa có source ứng dụng hoặc Git repository.

## 2. Đối chiếu lý thuyết và sản phẩm

| Report | Cách áp dụng | Minh chứng cần thu |
|---|---|---|
| §1.1–1.3, Bảng 1 | Tạo đề theo yêu cầu, giới hạn lặp thao tác cho phiên | T05, T07. Mở trang chưa sinh đề, hiển thị kết quả và cooldown |
| §1.4, Bảng 2 | Slider minh họa nhận thức. PoW và quota minh họa chi phí. Quyền Admin tách khỏi kết quả CAPTCHA | T04, T08, T11. Ghi thời gian và số phép tính. Không thực hiện ủy quyền AI Agent |
| §2.1, Hình 3 | Ground truth là tọa độ X của mask. Đáp án hợp lệ là một khoảng quanh X | T03, T06. So sánh biên hai phía bằng dữ liệu kiểm thử nội bộ |
| §2.3.1 Random | Lấy mẫu ảnh, crop, vị trí và cạnh ghép | T03. So sánh nhiều seed kiểm thử. Công thức N^L của Text CAPTCHA không áp dụng cho Slider |
| §2.3.2 Distortion | Noise, Gaussian Blur và vùng giả theo preset | T03. Cùng ảnh và vị trí, đổi từng tham số trong test để tách ảnh hưởng |
| §2.3.3 Dataset | Ảnh phong cảnh làm đầu vào. Khác Asirra, đáp án do hình học tạo ra | T03. Kiểm đếm ảnh đã dùng, ghi ID ảnh và lý do loại mẫu |
| §2.3.4 Procedural | Dùng chung Bézier mask để cắt mảnh và tạo vùng khuyết | T03. Đối chiếu mask, biên, vùng giả và vị trí đích |
| §2.3.5 AI-based | Chỉ nghiên cứu trong báo cáo | Không tạo ảnh bằng AI. Điểm Adaptive dựa trên quy tắc |
| §2.3.6 Computational | Argon2id với k bit 0 đầu. Ví dụ Friendly Captcha trong report dùng điều kiện khác | T04. Kết quả Python và WASM khớp trên cùng bộ dữ liệu mẫu |
| §2.4, Bảng 5 | So sánh đóng góp và chi phí của từng bước | T11. Đo từng công đoạn trong test, không thêm nút tắt cơ chế trên Admin |
| §2.5, Hình 10 | Phối hợp bốn kỹ thuật ở Slider với PoW khi xác minh | T05–T10. Ghi lại nhánh thành công, chờ, thử lại, đổi đề và lỗi dịch vụ |

### 2.1. Mười yêu cầu tại Bảng 3 của report

| ID | Yêu cầu | Điều kiện kiểm chứng |
|---|---|---|
| R01 | Kerckhoffs | T01, T08. Có thể chia sẻ source và cấu hình mẫu mà không kèm khóa ký, PIN hay DB thật. Đây là kiểm tra thiết kế |
| R02 | Answer Confidentiality | T05. Danh sách trường JSON công khai không chứa target_x, đáp án hoặc metadata tọa độ đích |
| R03 | Information Disclosure | T06. Lỗi chỉ nêu trạng thái xử lý cần thiết, không trả sai lệch, stack trace hoặc dữ liệu bí mật |
| R04 | Unpredictability | T03. RNG sản xuất dùng secrets, fixture cố định chỉ có trong test. Rà cả mã và cấu hình |
| R05 | Diversity | T03, T11. Đếm ảnh, hình dạng, vùng đích và tỷ lệ trùng. Không suy diễn độ ngẫu nhiên từ số mẫu nhỏ |
| R06 | Solvability | T03. Một vùng đích đúng theo hình học, loại mẫu thiếu chi tiết. Rà mù bằng mắt một tập mẫu từng mức để phát hiện mơ hồ |
| R07 | Automatic Verifiability | T06. Hai fixture độc lập có cùng trạng thái và đầu vào cho cùng quyết định. Mỗi challenge chỉ cấp tối đa một token |
| R08 | Cost Asymmetry | T04, T11. Đếm số lượt tính PoW ở client, số lần kiểm chứng ở server và thời gian riêng từng phía |
| R09 | Difficulty Calibration | T08, T11. Đo tỷ lệ hoàn thành, bỏ cuộc và thời gian theo mức, thiết bị. Báo cáo cả khi mức Hard chưa tạo khác biệt rõ |
| R10 | Accessibility | T07, T11. Mô tả mục đích, bàn phím, focus và thông báo trạng thái. Slider vẫn cần thị giác, nên ghi **đáp ứng một phần** đến khi có phương thức cảm nhận khác |

### 2.2. Khác biệt cần xử lý trước nghiệm thu

- Sơ đồ trong project còn ghi Session + IP và TTL 300s. T11 sửa theo Session và TTL 300/300/180s. Bổ sung bước chọn mức trước khi kiểm tra quota. Giữ nguyên Hình 10 của report vì đó là quy trình tổng quát.
- Hình 10 có nhánh cho qua, đổi hình thức tiếp cận và cấp đề mới. Demo luôn xác minh. Nếu còn lượt, giữ đề cho lần kéo lại. Hết hạn hoặc hết lượt mới xin đề mới. Không đánh đồng đổi ảnh với lựa chọn tiếp cận khác.
- Lỗi sinh ảnh là lỗi nội bộ. Cho phép một lần sinh đầu và tối đa ba lần sinh lại. Không trừ lượt giải của người dùng. Hết số lần sinh lại thì dừng và báo lỗi.
- §1.4 đặt điều kiện C_abuse > R_abuse. Demo chỉ đo chi phí tính toán và quota. Để kết luận bất đẳng thức này cần dữ liệu chi phí, doanh thu và cùng khoảng đo.

## 3. Quyết định triển khai (D1–D5)

Phần này cụ thể hóa các điểm còn mở tại §9 của đặc tả. Sử dụng các giá trị sau ngay khi build. T01 đồng bộ §9 của ARCHITECTURE.md với các quyết định này và giữ nguyên bảng preset §5. Các tham số là cấu hình khởi điểm cho demo, không phải kết quả tối ưu thực nghiệm.

**D1. Tính điểm trước init.** Dùng thời gian server. Chỉ đếm init đã được chấp nhận trong (now − 60s, now]. Dùng bảng điểm dưới đây để Medium có thể xuất hiện trước lượt thứ 11.

| Tín hiệu | Miền giá trị → điểm |
|---|---|
| Lượt init trước yêu cầu hiện tại | 0–3 → 0, 4–6 → 10, 7–9 → 30, từ 10 → 40 |
| Chuỗi sai chưa được giải đúng | 0 → 0, 1–2 → 10, 3–4 → 20, từ 5 → 35 |
| Lần bắt đầu cooldown trong 30 phút | 0 → 0, 1 → 10, 2 → 15, từ 3 → 25 |

Reset chuỗi sai sau khi giải đúng hoặc sau 5 phút kể từ lần sai cuối. Mỗi khoảng chờ chỉ ghi một lần. Khi đang chờ, trả thời gian còn lại làm tròn lên theo giây. Khi hết chờ, tính lại điểm và kiểm tra lại quota. Không tính 429 là lượt được phép sinh. Ghi lượt được phép ngay khi qua quota, kể cả khi bước sinh ảnh sau đó lỗi; đây là số lượt init đã được chấp nhận, không phải số đề phát hành. Không hạ mức nhằm né hạn mức đã chạm.

**D2. Độ khó.** Mode cố định dùng k_base. Adaptive lấy mức theo điểm rồi chọn `k = min(k_max, k_base + floor((score - lower_bound) / 10))`, với lower_bound bằng 0, 30, 70. Kiểm tra mức có thể thực sự cấp đề trước khi đánh giá hiệu quả. Ví dụ 7 lượt, 0 sai, 0 cooldown → 30 điểm, Medium, còn 3 lượt trước lần xin này. 10 lượt, 0 sai, 0 cooldown → 40 điểm, Medium, từ chối. 4 lượt, 5 sai, 3 cooldown đã kết thúc → 70 điểm, Hard, vẫn còn 2 lượt. Điểm 29, 69 là ca kiểm thử riêng của hàm phân mức dù bảng điểm hiện tại không sinh được hai giá trị đó.

**D3. API.** Timestamps UTC theo giây, so sánh hết hạn bằng now >= expires_at. ID, token, salt, nonce là chuỗi. x là số hữu hạn theo ảnh gốc. Các trường kích thước, lượt, thời gian còn lại và tham số PoW là số nguyên. verified và ok là boolean. Ảnh là data URL. Với lỗi HTTP dùng `{"reason":"...", "retry_after":30}`, chỉ có retry_after khi 429. Sai lời giải hợp lệ về cấu trúc trả 200, verified=false, reason và attempts_left. Chỉ thị retry gồm retry_slider, retry_pow, reset. Thêm POST và DELETE tại /admin/session cho đăng nhập và đăng xuất. Giữ nguyên hai API của widget. Verify thành công trả bổ sung snap_x để căn mảnh ghép sau khi đề đã đóng; init và verify không thành công tuyệt đối không trả tọa độ đích. Trường width/height là kích thước ảnh nền gốc; lấy kích thước mảnh từ PNG, y là tọa độ mép trên mảnh trong ảnh gốc. POST /admin/session nhận pin dưới dạng chuỗi, trả ok=true hoặc 401 khi sai, 429 khi đang cooldown; DELETE trả ok=true. Từ chối cấu trúc chứa trường không khai báo bằng 422. /admin/config nhận đúng một trường preset. Các thời gian TTL được tính bằng đồng hồ server.

**D4. Lưu trạng thái.** Bổ sung closed_at cho challenges và tokens, last_failure_at cho rate_limit_state, token_ttl_sec và preset cho challenges. Trạng thái challenge gồm pending, verified, exhausted, expired, invalidated. Dùng UNIQUE cho tokens.challenge_id, giữ challenge_id như định danh tham chiếu lịch sử, không khai báo khóa ngoại từ tokens sang challenges vì hai loại dữ liệu có thời gian lưu độc lập. Chỉ phát hành token trong cùng giao dịch đóng challenge và lưu đủ session_id, expires_at, status; khi submit chỉ dùng dữ liệu token. Cleanup xóa từng bản ghi quá 600 giây từ thời điểm đóng tương ứng; đối với bản ghi tự hết hạn sử dụng expires_at làm mốc đóng, không kéo dài thời gian lưu vì cleanup chạy muộn. Một phiên có một widget đang hoạt động. Lần init mới hủy đề/token còn hoạt động trước đó, kể cả khi bị 429. Các thao tác thay thế, kiểm tra và cập nhật của cùng phiên phải có thứ tự nhất quán; khi hai tab cùng sử dụng, tab có đề mới nhất là phiên bản đang hoạt động. Không thêm bảng phiên.

**D5. Trạng thái quản trị.** Với một tiến trình, lưu phiên admin và bộ đếm sai trong bộ nhớ server, tách cookie admin khỏi phiên widget. Khi khởi động lại, đăng nhập lại. Đọc PIN đã cấu hình trong `.env` và dùng PIN thử nghiệm riêng khi chạy test. Cấu hình mode lưu SQLite nên vẫn còn sau restart. Giữ TTL và cooldown admin theo đặc tả.

## 4. Bản đồ file và thứ tự triển khai

| File dự kiến | Trách nhiệm |
|---|---|
| app/main.py, app/config.py, app/middleware.py | Khởi động, đọc cấu hình, nhận diện phiên |
| app/database.py | SQLite, giao dịch, dọn dữ liệu |
| app/engines/slider.py, pow.py, adaptive.py, ratelimit.py, verification.py | Sinh ảnh, PoW, tính điểm, quota và chuyển trạng thái |
| app/routers/captcha.py, pages.py, admin.py | Widget API, form, trang và quyền quản trị |
| app/templates/index.html, admin.html | Hai giao diện |
| app/static/captcha.js, js/pow-worker.js, js/admin.js, css/style.css, vendor/ | Widget đúng URL §3.3, Worker, UI và thư viện offline |
| tests/ | Fixture, unit test, tích hợp, E2E, ma trận và đo hiệu năng |
| README.md, docs/pipeline.svg | Hướng dẫn chạy, diễn tập, sơ đồ đúng với bản build |

Thứ tự thực hiện T01 → T02 → T03 → T04 → T05 → T06 → T07 → T08 → T09 → T10 → T11. T03 và T04 độc lập sau khi biết cấu hình. Bản demo đầu tiên chạy từ đầu đến cuối tại T07. Chỉ nghiệm thu sau T11.

**Cách đọc checklist.** Mỗi test là đoạn thân tối thiểu trong file đã chỉ định. Import hàm từ file sinh ra nó. Tên fixture là tham số của test. Lệnh chạy tại gốc hybrid_captcha/ trong venv. Mỗi task kết thúc bằng một mốc lưu riêng. Thư mục chưa dùng Git, nên mặc định lưu bằng bản sao ngoài project chỉ gồm các file đã liệt kê ở task. Nếu đã có repository khi triển khai, commit đúng các file đó theo mã task. Không sao chép .env hoặc DB đang chạy.

## 5. Checklist triển khai theo TDD

Mỗi bước đỏ phải chỉ ra hành vi còn thiếu. Nếu kiểm thử dừng vì thiếu dependency hoặc lỗi môi trường, sửa môi trường rồi chạy lại. Các đoạn assert dùng fixture được khai báo trong task tương ứng. Khởi tạo tests/__init__.py ở T01 để chạy công cụ dưới dạng module. Với các task tích hợp, triển khai fixture trước khi chạy bước đỏ. Các fixture chỉ gọi giao diện công khai của thành phần được kiểm.

### Task 1. Khởi động offline và cấu hình

**Files:** `ARCHITECTURE.md`, `app/main.py`, `app/config.py`, `requirements.txt`, `requirements-dev.txt`, `.env.example`, `.gitignore`, `app/static/vendor/swagger-ui-bundle.js`, `app/static/vendor/swagger-ui.css`, `tests/conftest.py`, `tests/__init__.py`. Test `tests/test_config.py`.

**Interfaces:** Đầu vào gồm Python 3.12, §2 và §5. Đầu ra gồm config.load_settings() → Settings, main.create_app(settings) → FastAPI. Fixture client dùng TestClient, clock.set(seconds) điều khiển thời gian.

- [x] **T01.1** Viết test sau trong `tests/test_config.py` cùng các fixture cần thiết.

```python
def test_presets():
    assert [p.tolerance for p in load_settings().presets.values()] == [8, 5, 3]
```

- [x] **T01.2** Chạy `python -m pytest tests/test_config.py::test_presets -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T01.3** Dùng python3.12 -m venv .venv, kích hoạt venv, cài pytest và httpx để chạy red. Ghi dependency và phiên bản dùng được, tách test khỏi runtime. Định nghĩa presets theo thứ tự Easy, Medium, Hard. Đồng bộ các điểm còn mở §9 của ARCHITECTURE.md với D1–D5, giữ nguyên các giá trị đã chốt. Phục vụ Swagger UI tại /docs từ vendor local. Tạo fixture settings, DB tạm và clock, dùng khóa test riêng.
- [x] **T01.4** Bổ sung kiểm thử nghiệm thu. Đối chiếu toàn bộ 13 dòng §5. /docs và OpenAPI tải được khi ngắt Internet. Bỏ qua .venv, .env, DB và cache trong Git.
- [x] **T01.5** Chạy `python -m pytest tests/test_config.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T01.6** Lưu mốc `T01 config` với các file vừa kiểm tra.

### Task 2. SQLite và phiên người dùng

**Files:** `app/database.py`, `app/middleware.py`, `app/main.py`, `tests/conftest.py`. Test `tests/test_storage.py`.

**Interfaces:** Đầu vào gồm Settings, clock của T01. Đầu ra gồm database.connect(path) → sqlite3.Connection, cleanup(db, now) → int, middleware.session_id(request) → str. Fixture db dùng file tạm thật.

- [x] **T02.1** Viết test sau trong `tests/test_storage.py` cùng các fixture cần thiết.

```python
def test_cleanup_independent_retention(db):
    seed_linked_rows(db, challenge_closed=0, token_closed=200)
    assert cleanup(db, 601) == 1
    assert cleanup(db, 801) == 1
```

- [x] **T02.2** Chạy `python -m pytest tests/test_storage.py::test_cleanup_independent_retention -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T02.3** Tạo năm bảng §6.1 theo D4. ID và JSON dùng TEXT, bộ đếm INTEGER, thời gian REAL. Khóa chính theo id, token, session_id hoặc key tương ứng. Bật WAL trên DB file. Dùng UNIQUE cho tokens.challenge_id, kiểm tra liên kết khi phát hành token trong cùng giao dịch đóng challenge. Không đặt FK làm phụ thuộc thời gian lưu. Lập index cho hạn dùng, closed_at và events.created_at. Middleware cấp và xác minh cookie HttpOnly. Viết helper seed_linked_rows chỉ chèn một cặp bản ghi đã đóng.
- [x] **T02.4** Bổ sung kiểm thử nghiệm thu. RF5 theo phương án lưu độc lập. Kiểm tra bản ghi token vẫn được giữ sau khi challenge bị dọn nếu chưa hết thời gian lưu của token. Với TTL mặc định token lúc này đã hết hiệu lực, /submit phải từ chối. Kiểm tra bản ghi token chỉ bị xóa khi quá thời gian lưu riêng. Kiểm tra trạng thái hiệu lực trước cleanup, dọn lần hai tại cùng mốc trả 0. Kiểm tra cookie mới, hợp lệ, sai chữ ký và config không bị xóa.
- [x] **T02.5** Chạy `python -m pytest tests/test_storage.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T02.6** Lưu mốc `T02 storage` với các file vừa kiểm tra.

### Task 3. Sinh Slider và chấm sai số

**Files:** `app/engines/slider.py`, `tests/conftest.py`. Test `tests/test_slider.py`.

**Interfaces:** Đầu vào gồm Settings.presets, dataset/ và ảnh fixture. Đầu ra gồm slider.generate(preset, images, rng) → Puzzle, slider.accepts(x, target_x, tolerance) → bool. Puzzle có bg_image, piece_image, y, width, height, target_x.

- [x] **T03.1** Viết test sau trong `tests/test_slider.py` cùng các fixture cần thiết.

```python
def test_edges():
    assert [accepts(x, 120, 5) for x in (114,115,125,126)] == [False, True, True, False]
```

- [x] **T03.2** Chạy `python -m pytest tests/test_slider.py::test_edges -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T03.3** Crop theo tỷ lệ 9:5, resize 360×200. Dùng secrets.SystemRandom trong ứng dụng. Tạo mask Bézier, cắt PNG alpha và nền khuyết. Áp dụng biến dạng §5, loại mẫu chồng lấn, vượt biên hoặc thiếu chi tiết. Ghi rõ ngưỡng lọc ảnh trong config sau khi rà mẫu.
- [x] **T03.4** Bổ sung kiểm thử nghiệm thu. Kiểm tra mỗi ảnh ở ba mức, cả hai biên ±ε. Ép lỗi QC ba lần rồi thành công ở lần bốn, và bốn lần đều lỗi. Kiểm tra hình ảnh công khai không chứa metadata đích.
- [x] **T03.5** Chạy `python -m pytest tests/test_slider.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T03.6** Lưu mốc `T03 slider` với các file vừa kiểm tra.

### Task 4. Đồng nhất PoW Python và WASM

**Files:** `app/engines/pow.py`, `app/static/js/pow-worker.js`, `app/static/vendor/argon2.js`, `app/static/vendor/argon2.wasm`, `tests/fixtures/pow.json`. Test `tests/test_pow.py`.

**Interfaces:** Đầu vào gồm Preset §5, challenge_id và salt do server tạo. Đầu ra gồm pow.verify_pow(spec, nonce: str) → bool, Worker nhận spec và trả challenge_id, nonce, duration_ms. Fixture spec chứa id, salt, difficulty, mem_kb, time_cost.

- [x] **T04.1** Viết test sau trong `tests/test_pow.py` cùng các fixture cần thiết.

```python
def test_pow_vectors(vectors):
    for v in vectors:
        assert verify_pow(v.spec, v.nonce) == v.expected
```

- [x] **T04.2** Chạy `python -m pytest tests/test_pow.py::test_pow_vectors -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T04.3** Tạo vector chung trước code. Dùng UTF-8 của id, dấu hai chấm và nonce thập phân chuẩn, salt 16 byte mã hóa hex khi truyền và giải mã trước khi tính. Argon2id v19, 1024 KiB, t=1, p=1, 32 byte đầu ra, đếm bit 0 từ bit cao nhất. Dùng thư viện hai phía, giữ license và phiên bản trong vendor.
- [x] **T04.4** Bổ sung kiểm thử nghiệm thu. So từng byte đầu ra Python và trình duyệt, gồm k=6…11 và hai phía của điều kiện chấp nhận. Đọc file WASM local. Ghi riêng số phép tính thực tế, không coi thời gian client báo là tín hiệu chấm.
- [x] **T04.5** Chạy `python -m pytest tests/test_pow.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T04.6** Lưu mốc `T04 pow` với các file vừa kiểm tra.

### Task 5. Adaptive, quota và API khởi tạo

**Files:** `app/engines/adaptive.py`, `app/engines/ratelimit.py`, `app/routers/captcha.py`, `app/main.py`. Test `tests/test_init.py`.

**Interfaces:** Đầu vào gồm T02–T04, D1–D3. Đầu ra gồm adaptive.score(n, fails, cooldowns) → int, tier(score) → str, ratelimit.reserve(db, sid, now, mode) → Decision, POST /captcha/init.

- [x] **T05.1** Viết test sau trong `tests/test_init.py` cùng các fixture cần thiết.

```python
def test_transition():
    assert [tier(i) for i in (0,29,30,69,70,100)] == ["Easy","Easy","Medium","Medium","Hard","Hard"]
    assert score(7,0,0) == 30
```

- [x] **T05.2** Chạy `python -m pytest tests/test_init.py::test_transition -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T05.3** Đọc lịch sử, tính điểm, chọn preset và k rồi kiểm tra quota trong giao dịch ngắn. Chỉ ghi nhận lượt được phép, gồm lượt đã qua quota nhưng sinh ảnh lỗi. Sinh ảnh ngoài khóa ghi, lưu đề cùng snapshot cấu hình. Reset thu hồi token cũ kể cả khi bị 429. Lỗi QC không tăng attempts hoặc fail_streak.
- [x] **T05.4** Bổ sung kiểm thử nghiệm thu. RF2. Tại giây 0 đến 9 tạo 10 đề Easy, đổi Medium, giây 10 trả 429 và retry_after=120, giây 11 còn 119. Sau 130 kiểm tra lại. Đối chiếu JSON §3.2.
- [x] **T05.5** Chạy `python -m pytest tests/test_init.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T05.6** Lưu mốc `T05 init` với các file vừa kiểm tra.

### Task 6. Xác minh và tiêu thụ token

**Files:** `app/engines/verification.py`, `app/routers/captcha.py`, `app/routers/pages.py`, `app/main.py`. Test `tests/test_verify.py`.

**Interfaces:** Đầu vào gồm T02–T05, clock và DB tạm. Đầu ra gồm verification.verify(db, sid, payload, now) → Verdict, consume(db, sid, token, now) → bool. POST /captcha/verify và POST /submit.

- [x] **T06.1** Viết test sau trong `tests/test_verify.py` cùng các fixture cần thiết.

```python
def test_single_use(active_token, submit_pair):
    results = submit_pair(active_token)
    assert sorted(results) == [200, 400]
```

- [x] **T06.2** Chạy `python -m pytest tests/test_verify.py::test_single_use -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T06.3** Tạo fixture active_token và submit_pair dùng hai kết nối DB với cùng phiên thử nghiệm, đồng bộ thời điểm gửi. Chấm theo §3.5, cập nhật có điều kiện trong giao dịch, cấp secrets.token_urlsafe(32) đúng một lần. Chỉ chuyển active sang consumed khi phiên và hạn đúng, không phụ thuộc bản ghi challenge đã bị dọn. Trả snap_x sau khi xác minh thành công. Không lưu trường đăng nhập demo.
- [x] **T06.4** Bổ sung kiểm thử nghiệm thu. RF4. Kiểm tra đúng/sai Slider × PoW, một lượt sai chỉ tăng một lần. Kiểm tra retry, sai phiên, hết hạn đúng biên, reset, hết lượt và hai verify đồng thời. Chỉ một token được phát hành.
- [x] **T06.5** Chạy `python -m pytest tests/test_verify.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T06.6** Lưu mốc `T06 verify` với các file vừa kiểm tra.

### Task 7. Widget và trang Demo Login

**Files:** `app/templates/index.html`, `app/static/captcha.js`, `app/static/css/style.css`, `app/routers/pages.py`, `tests/conftest.py`. Test `tests/test_widget.py`.

**Interfaces:** Đầu vào gồm Hai API widget và /submit, Worker T04. Đầu ra gồm GET /, render(), execute(), reset(), getResponse(), remove() theo §3.3. Fixture widget điều khiển trang Playwright với server test local.

- [x] **T07.1** Viết test sau trong `tests/test_widget.py` cùng các fixture cần thiết.

```python
def test_resize_and_reset(widget):
    assert widget.to_image_x(60, 180) == 120
    widget.reset_while_running()
    assert widget.old_worker_result_ignored()
```

- [x] **T07.2** Chạy `python -m pytest tests/test_widget.py::test_resize_and_reset -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T07.3** Dùng Canvas, cố định Y, quy đổi X về lưới gốc theo chiều rộng hiển thị và điểm nắm mảnh ghép. Dùng cùng hàm quy đổi trong fixture và UI. Chạy Worker song song, chỉ verify khi cả hai đã sẵn sàng. Dừng Worker khi reset/remove, kiểm tra ID phản hồi. Snap đến snap_x sau verified=true.
- [x] **T07.4** Bổ sung kiểm thử nghiệm thu. RF1 và RF3. Tải trang sinh 0 đề, click sinh 1 đề. Kiểm tra thứ tự hoàn tất hai nhánh, kéo lại, timeout, thông báo lỗi và gửi form thật. Bàn phím, chuột, cảm ứng, nhãn và focus đều dùng được.
- [x] **T07.5** Chạy `python -m pytest tests/test_widget.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T07.6** Lưu mốc `T07 widget` với các file vừa kiểm tra.

### Task 8. Admin và thống kê

**Files:** `app/routers/admin.py`, `app/templates/admin.html`, `app/static/js/admin.js`, `app/main.py`. Test `tests/test_admin.py`.

**Interfaces:** Đầu vào gồm T01–T02, T05–T07 và D5. Đầu ra gồm GET /admin, POST và DELETE /admin/session, GET và PUT /admin/config, GET /admin/stats. Fixture admin là client đã đăng nhập thử.

- [x] **T08.1** Viết test sau trong `tests/test_admin.py` cùng các fixture cần thiết.

```python
def test_admin_scope(admin):
    assert admin.put("/admin/config", json={"preset":"Adaptive"}).status_code == 200
    assert admin.put("/admin/config", json={"preset":"Hard","noise":0}).status_code == 422
```

- [x] **T08.2** Chạy `python -m pytest tests/test_admin.py::test_admin_scope -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T08.3** Tách PIN khỏi Demo Login. Phiên admin có chữ ký HttpOnly, hiệu lực 1800 giây, sai 5 lần chờ 300 giây. Kiểm tra quyền tại server cho từng API. Đọc thống kê khi mở trang, không polling. Đếm riêng lượt init, verified=true/false, 429 và độ trễ.
- [x] **T08.4** Bổ sung kiểm thử nghiệm thu. Kiểm tra 4/5/6 lần nhập, giây 299/300/301 và 1799/1800/1801, logout, đổi mode giữa lúc giải, không có dữ liệu, cấu hình còn sau restart.
- [x] **T08.5** Chạy `python -m pytest tests/test_admin.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T08.6** Lưu mốc `T08 admin` với các file vừa kiểm tra.

### Task 9. Lập danh mục tổ hợp và kết quả kỳ vọng

**Files:** `tests/cases.py`, `tests/oracle.py`. Test `tests/test_matrix.py`.

**Interfaces:** Đầu vào gồm Các bảng ở mục 6 và quyết định D1–D5. Đầu ra gồm cases.enumerate_cases() → Iterator[Case], oracle.expected(case) → Expected, tests/cases.py xuất manifest JSONL.

- [x] **T09.1** Viết test sau trong `tests/test_matrix.py` cùng các fixture cần thiết.

```python
def test_manifest(ids, excluded, raw_count):
    assert len(ids) == len(set(ids)) > 0
    assert len(ids) + len(excluded) == raw_count
    assert all(row.reason for row in excluded)
```

- [x] **T09.2** Chạy `python -m pytest tests/test_matrix.py::test_manifest -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T09.3** Tạo fixture ids, excluded và raw_count từ cùng phiên bản manifest. Dùng itertools.product theo nhóm và mô hình chuyển trạng thái cho luồng E2E. Tạo ID ổn định từ dữ liệu ca đã chuẩn hóa. Oracle dùng bảng quyết định độc lập, không gọi hàm đang test.
- [x] **T09.4** Bổ sung kiểm thử nghiệm thu. Đối chiếu tổng theo từng nhóm và kiểm tra lại từng quy tắc loại. Khóa phiên bản manifest trước khi chạy, không tự giảm mẫu số vì ca khó thực hiện.
- [x] **T09.5** Chạy `python -m pytest tests/test_matrix.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T09.6** Lưu mốc `T09 matrix` với các file vừa kiểm tra.

### Task 10. Chạy toàn bộ ma trận tự động

**Files:** `tests/test_full.py`, `tests/conftest.py`, `tests/coverage_report.py`. Test `tests/test_full.py`.

**Interfaces:** Đầu vào gồm Case, Expected và manifest T09. Đầu ra gồm run_case(case) → Observed, coverage_report.summarize(manifest, results) → Summary. Ghi kết quả từng ID riêng theo đợt.

- [x] **T10.1** Viết test sau trong `tests/test_full.py` cùng các fixture cần thiết.

```python
def test_expected_outcome(case):
    assert run_case(case) == expected(case)
```

- [x] **T10.2** Chạy `python -m pytest tests/test_full.py::test_expected_outcome -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T10.3** Tham số hóa fixture case, dùng đồng hồ giả và fixture tái lập. Mỗi kết quả ghi case_id, build, seed, expected, actual, db_delta, status và bằng chứng. So sánh theo ID duy nhất, phát hiện trùng, thiếu hoặc khác phiên bản.
- [x] **T10.4** Bổ sung kiểm thử nghiệm thu. Chạy python -m pytest tests -q, sau đó python -m tests.coverage_report. Chạy lại lệnh tổng hợp sau khi nhập kết quả thiết bị thật ở T11. Kết thúc T10 khi tất cả ID tự động PASS, không còn missing hoặc failed trong nhóm tự động. Ca thiết bị thật chưa chạy giữ trạng thái pending đến T11; T11 phải có phiếu chạy thật mới tính PASS.
- [x] **T10.5** Chạy `python -m pytest tests/test_full.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T10.6** Lưu mốc `T10 full` với các file vừa kiểm tra.

### Task 11. Đo hiệu năng, diễn tập và bàn giao

**Files:** `tests/test_release.py`, `tests/benchmark.py`, `docs/pipeline.svg`, `README.md`. Test `tests/test_release.py`.

**Interfaces:** Đầu vào gồm Bản chạy T08, kết quả T10, mục 7. Đầu ra gồm benchmark.measure(mode, device) → Sample, README chứa lệnh chạy, giới hạn và bảng đối chiếu.

- [x] **T11.1** Viết test sau trong `tests/test_release.py` cùng các fixture cần thiết.

```python
def test_offline_release(offline_run):
    assert offline_run.form_accepted
    assert offline_run.external_requests == []
    assert offline_run.docs_loaded
```

- [x] **T11.2** Chạy `python -m pytest tests/test_release.py::test_offline_release -v`. Kỳ vọng FAIL trước khi có chức năng.
- [x] **T11.3** Dùng fixture offline_run chạy web thật với mạng ngoài bị tắt. Chạy python -m tests.benchmark cho các phép đo server, dùng trình duyệt ghi số liệu Worker. Đồng bộ SVG và README theo mục 2.2, kiểm tra lại các liên kết khi mở trên máy thứ hai.
- [ ] **T11.4** Bổ sung kiểm thử nghiệm thu. Hoàn thành các ca thiết bị thật còn pending, nhập bằng chứng và chạy lại coverage_report để xác nhận G3. Lặp lại kịch bản mục 7 sau khi khởi động lại. Kiểm tra tài liệu không chứa bí mật, thống kê tái tính được và test hồi quy sau thay đổi cuối cùng.
- [x] **T11.5** Chạy `python -m pytest tests/test_release.py -q`. Kỳ vọng toàn bộ test trong file PASS.
- [x] **T11.6** Lưu mốc `T11 release` với các file vừa kiểm tra.

## 6. Miền kiểm thử cho T09–T11

Các con số dưới đây là **số ca dự kiến trước khi loại trừ**, chưa phải kết quả chạy. Dùng miền này làm phạm vi kiểm thử mặc định và khóa manifest trước khi chạy. Mỗi tổ hợp giữ cả giá trị đầu vào và kết quả mong đợi. Với thời gian, dùng mốc −1 ms, đúng ngưỡng và +1 ms. Với số nguyên dùng −1, 0, +1 quanh từng ngưỡng.

| Nhóm | Miền và điều kiện hoàn thành |
|---|---|
| Ảnh thật | 200 ảnh × 3 preset × 81 tổ hợp cạnh (3 dạng trên 4 cạnh) × 3 vùng X × 3 vùng Y = 437.400 tổ hợp hình học. Dùng biên trái/giữa/phải và trên/giữa/dưới của miền đặt hợp lệ, một seed tái lập cho từng ID. Cấu hình blur, decoy và noise đi theo preset |
| QC | Chạy riêng nhánh đạt ngay, đạt sau 1/2/3 lần sinh lại và thất bại cả 4 lần. Dùng chuỗi fixture gồm đạt, thiếu chi tiết, vượt biên, chồng lấn, mơ hồ. Dừng tại lần đạt đầu tiên. Lưu từng nguyên nhân |
| Điểm | 4 nhóm tần suất × 4 nhóm sai × 4 nhóm cooldown = 64 tổ hợp điểm trước lọc. Giao với 4 mode và 4 trạng thái trước (mới, Easy, Medium, Hard). Kiểm riêng mọi điểm nguyên 0…100 và biên của từng nhóm |
| Quota | Từng preset × số lượt từ 0 đến 16 và lớp cao hơn × trạng thái chờ × mốc cửa sổ 60s. Kiểm thêm chuyển từ mỗi mức sang mỗi mức với lịch sử cũ. Hết chờ phải kiểm tra lại số lượt |
| Verify | Phiên đúng hoặc khác, ID tồn tại hoặc thiếu, mọi trạng thái D4, các mốc TTL, 0…max_attempts+1, PoW đúng/sai, sai số X tại 0 và ±(ε−1), ±ε, ±(ε+1). Kiểm schema thiếu trường, sai kiểu, giá trị ngoài miền riêng |
| Token | Đúng/sai phiên × active/consumed/revoked × 3 mốc TTL × gửi đơn/hai lần đồng thời × 3 preset = 108 tổ hợp thô. Thêm token thiếu và không tồn tại. Token hết hạn được suy ra từ thời gian |
| Admin và cleanup | Phiên chưa đăng nhập, hợp lệ, hết hạn, đã logout × đọc, đổi mức, xem thống kê, logout × 4 mode. Giao với trước/sau cleanup. So từng TTL lưu giữ và kiểm tra restart |
| E2E | Sinh tất cả đường đi đạt được từ render đến submit hoặc dừng. Xét 4 mode, mọi mức có thể cấp, Slider hoặc Worker xong trước hoặc cùng lúc, các kết quả retry, reset, quota và lỗi. Mỗi challenge thử đến max_attempts. Giới hạn kiểm thử cho mỗi chuỗi gồm 2 lần reset, 2 chu kỳ pause/resume và 1 lần đổi mode. Kiểm lần vượt biên riêng, không áp đặt giới hạn test lên ứng dụng |
| Thiết bị | Desktop Chromium và Firefox qua localhost và IP LAN, chuột và bàn phím. Điện thoại Chrome Android qua LAN, cảm ứng. Mỗi môi trường chạy ba mode cố định và Adaptive với cả ba mức hiệu lực. Thiếu thiết bị ghi blocked, không thay bằng giả lập rồi tính đạt |

**Kiểm soát số ca.** Sinh từng lô theo nhóm và seed, không tải toàn bộ ảnh kết quả vào RAM. Tách kiểm thử hàm với đầu vào giả lập khỏi E2E với Worker thật. Kiểm tra đủ các tổ hợp liên module của mô hình E2E. Đo trước một lô để dự trù thời gian. Mọi thu hẹp phạm vi phải được giải thích cụ thể và ghi phiên bản mới; không tính ca bị bỏ qua là PASS.

**Ví dụ về loại trừ.** Trạng thái vừa có phiên mới chưa từng phát sinh sự kiện vừa có ba cooldown của chính phiên đó mâu thuẫn. Ghi vào danh sách loại trừ E2E. Ngược lại một token hết hạn vẫn gửi được qua HTTP, do đó phải kiểm kết quả từ chối. Không gộp số liệu giữa ma trận kiểm thử và mẫu khảo sát người dùng.

## 7. Nghiệm thu, benchmark và demo

### 7.1. Các phép đo

| Câu hỏi | Phép đo | Điều kiện kết luận |
|---|---|---|
| Sinh đề tốn bao lâu? | Thời gian từ bắt đầu xử lý ảnh đến khi có payload, số lần QC phải sinh lại | Ghi p50, p95, số mẫu, tỷ lệ lỗi theo preset và máy chủ |
| PoW có thể chạy ẩn sau thao tác kéo? | Thời gian Worker, thời gian đến khi thả mảnh tính từ cùng mốc, thời gian chờ thêm sau khi thả | Tính chờ thêm = max(0, thời điểm PoW xong − thời điểm thả). Không cộng hai thời gian song song |
| Người dùng có hoàn thành được? | Số đề đạt, bỏ dở, hết hạn, lượt thử và thời gian thao tác | Công bố mẫu số. Tách người thật khỏi tự động hóa kiểm thử. Không gọi tỷ lệ này là tỷ lệ phát hiện bot |
| Đổi preset có tác dụng? | Lặp trên cùng tập ảnh, cùng thiết bị. So thời gian, tỷ lệ hoàn thành và phân phối chi phí PoW | Nêu kích thước mẫu, thứ tự thử và khác biệt quan sát được. Không khẳng định Hard tốt hơn nếu chưa đo |

Tiền kiểm hiệu năng bằng 5 lượt làm nóng rồi 30 lượt đo mỗi cấu hình trên từng thiết bị. Báo riêng lần tải lạnh WASM và dùng cùng bộ ảnh cho các mức. Đo server và browser bằng đồng hồ đơn điệu riêng. Với dữ liệu người dùng, chỉ lưu thông tin tổng hợp cần thiết. Không suy ra thời gian giải từ trường total_ms của một request. Nghiệm thu chức năng yêu cầu hoàn tất các kịch bản hợp lệ trong TTL đã cấu hình. Benchmark yêu cầu có đủ số mẫu, p50, p95 và tỷ lệ lỗi. Chưa đặt SLA độ trễ tuyệt đối vì phạm vi demo học tập; ghi rõ kết quả thực nghiệm để điều chỉnh preset nếu cần, chạy lại các test chịu ảnh hưởng và lưu cấu hình trước/sau.

### 7.2. Kịch bản trình diễn cho giảng viên

1. Chạy `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000` trong venv. Mở trang chủ và xác nhận chưa gọi init.
2. Chọn Easy. Tạo đề, thử sai, kéo lại đúng và gửi form. Trình bày điều kiện chấm X và sự khác nhau giữa TTL đề với TTL token.
3. Đổi Hard, tạo đề khác, chỉ ra kích thước, vùng giả và sai số đã thay đổi. Trình bày phép đo Worker song song với Slider.
4. Chọn Adaptive. Dùng kết quả test với đồng hồ giả để minh họa đổi mức và cooldown, tránh bắt người xem chờ 240 giây. Đối chiếu một phiên thật trên trang demo.
5. Mở Admin, chỉ ra số lượt, tỷ lệ đạt và lỗi. Đăng xuất, thử truy cập lại để xác nhận yêu cầu đăng nhập.
6. Trình diễn trên điện thoại qua LAN, đối chiếu bảng kết quả và nêu rõ giới hạn của demo.

### 7.3. Hồ sơ bàn giao

- [x] **E1** README hướng dẫn cài mới, chạy offline sau khi chuẩn bị dependency, dùng PIN cục bộ và kiểm tra từ điện thoại.
- [x] **E2** Bảng đối chiếu ghi từng R01–R10, ID test, kết quả, giới hạn và đường dẫn bằng chứng. Chụp riêng ảnh Easy, Medium và Hard.
- [x] **E3** Lưu manifest, kết quả theo ID, danh sách loại trừ, tổng số ca và log lỗi đã loại thông tin nhạy cảm. Tỷ lệ đạt = số ID đạt / tổng ID khả thi trong manifest đã khóa.
- [x] **E4** Bảng đo hiệu năng và kiểm thử sử dụng có tên thiết bị, trình duyệt, phiên bản, số mẫu và đơn vị.
- [x] **E5** Kiểm tra nguồn và giấy phép ảnh cùng thư viện đóng gói. Ghi nhận phần chưa đạt về khả năng tiếp cận và việc chưa đo khả năng phân biệt người với bot.

### 7.4. Definition of Done (điều kiện đóng kế hoạch)

- [x] **G1 — Yêu cầu đề bài:** Report đã có Overview và Generation Methods. Website sinh thử thách theo yêu cầu, kiểm tra kết quả, đổi đề và cho phép thực hiện form demo sau khi xác minh.
- [ ] **G2 — Kiến trúc:** Đủ ba cơ chế Slider Puzzle, Adaptive PoW và Rate Limiting; đủ bốn mode Admin; tham số chi tiết chỉ nằm ở cấu hình. Chạy trên cùng máy và thiết bị thứ hai qua LAN tin cậy.
- [ ] **G3 — Kiểm thử:** Hoàn thành 11 task. 100% ID khả thi trong manifest đã khóa có bằng chứng PASS; không còn lỗi, ca bị chặn hoặc ca chưa chạy. Công bố riêng các tổ hợp đã loại và lý do.
- [x] **G4 — Đối chiếu report:** Mỗi R01–R10 có bằng chứng và kết luận riêng. Năm phương pháp được áp dụng đúng phạm vi. AI-based chỉ nghiên cứu. R10 được ghi đáp ứng một phần; không tuyên bố chứng minh người thật hoặc chống bot tuyệt đối.
- [x] **G5 — Bàn giao:** README, bảng kết quả, benchmark và pipeline cập nhật theo ứng dụng thật. Hướng dẫn chạy lại trên môi trường sạch. Dữ liệu nhạy cảm không có trong mã, log và hồ sơ demo.

G1–G5 là điều kiện nghiệm thu bản demo đã chọn. Các giới hạn nghiên cứu chưa được giải quyết (Accessibility đầy đủ, khả năng phân biệt người với bot, hiệu quả kinh tế thực tế) phải được công bố, không được ghi là đã đạt. Khi một task lỗi, sửa nguyên nhân trong phạm vi task và chạy lại kiểm thử trước khi chuyển tiếp. Chỉ cập nhật trạng thái khi đã có kết quả thực tế.

## 8. Nguồn đối chiếu kỹ thuật

- Report §2.2, [W3C – Non-text Content](https://www.w3.org/WAI/WCAG22/Understanding/non-text-content.html) cho phạm vi yêu cầu tiếp cận.
- [FastAPI – Self-hosting docs assets](https://fastapi.tiangolo.com/how-to/custom-docs-ui-assets/) cho Swagger UI ngoại tuyến.
- [SQLite – Foreign Key Support](https://www.sqlite.org/foreignkeys.html) cho quan hệ token và challenge.
