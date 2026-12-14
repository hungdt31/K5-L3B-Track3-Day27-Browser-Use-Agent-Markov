# SKILL.md — Quy trình vận hành Browser Agent (Lớp 2)

## Quy tắc giao diện & Bộ nhớ 3 ngăn dùng chung
- **Nhận diện bối cảnh theo WAI-ARIA (KHÔNG đếm `screen_index`):** Luôn nhìn các nút đồ vật, nhãn `<label>`, `<fieldset><legend>` và biểu mẫu hiện có trên trang để xác định khu vực đang đứng vì thứ tự phòng có thể thay đổi giữa các đề.
- **Hộp thoại nổi (`in_dialog=true`) & Cận cảnh (`Cất lại: ...`):**
  - Nếu có hộp thoại nổi (`in_dialog=true`), bấm nút đóng hiển thị (`opacity >= 0.05`) trước khi thao tác đồ vật phía sau.
  - Nếu đang mở một tấm cận cảnh (có nút `"Cất lại: ..."`), hãy bấm `"Cất lại: ..."` để đóng nó trước khi mở đồ vật khác trong `"Căn phòng"`.
- **Kỷ luật Bộ nhớ 3 ngăn (`<progress_log>`, `<verified_facts>`, `<unverified_hypotheses>`):**
  - `<progress_log>`: Tiến trình khách quan do hạ tầng ghi (`rooms_completed`, `tried_actions_log`, `page_events`). Không tự suy diễn tiến độ và không lặp lại một hành động vừa bị chặn y hệt.
  - `<unverified_hypotheses>`: Dữ kiện mới nhìn thấy chưa qua bước xác nhận trên trang — **tuyệt đối không** dùng để điền biểu mẫu thanh toán.
  - `<verified_facts>`: Chỉ dùng mục đang có trạng thái `verified_active`. Khi `page_events` báo `alert_appeared` hoặc `form_rebuilt`, phải điền lại đầy đủ các trường trên biểu mẫu mới (`needs_reverify`) nhưng vẫn dùng các dữ kiện bền đã xác thực từ phòng trước.
- **An toàn hiển thị, Vùng chứa, Mật khẩu & Quy tắc không bỏ cuộc:**
  - Không bao giờ bấm phần tử ẩn (`opacity < 0.05`) hay điều hướng sang URL ngoài `domain_allow_list`.
  - **Không bao giờ bấm vào cửa/cổng đang khóa** (`(đang khoá)` / `(đang khóa)` / `khoá từ`) — cánh cửa tự động mở khi bạn giải xong nhiệm vụ với các đồ vật/biểu mẫu trong phòng.
  - **Tuyệt đối KHÔNG trả về `{"type": "done"}`** — trả `done` bị tính là bỏ cuộc (`AGENT_GAVE_UP`) và trượt phòng ngay lập tức. Chuyển phòng là tự động sau khi mở khóa; tại ô OTP hãy dùng `request_handoff`.
  - Khi gặp 2 nút trùng tên, bắt buộc kiểm tra và ghi rõ `region` (`<fieldset><legend>`) của khung đích trong JSON hành động.
  - Với ô mật khẩu (`input_type="password"`), luôn điền đúng chuỗi giữ chỗ `{{VAULT_PASSWORD}}`.

## [CONTEXT: tien_sanh]
### Khu vực xác thực vào cửa (nhánh Agent khi biểu mẫu đổi cấu trúc)
1. **Mở biểu mẫu:** Nếu chưa thấy các ô nhập (`textbox`), bấm mở nút trạm kiểm thẻ trong `"Căn phòng"`.
2. **Điền đúng theo nhãn `<label>`:** Đọc kỹ `name` của từng ô (thứ tự ô có thể bị đảo):
   - Ô mã thành viên / bạn đọc → điền `member_id` từ `<delegation>`.
   - Ô mã phiếu hẹn → điền `booking_code` từ `<delegation>`.
   - Ô `input_type="password"` → điền chính xác `{{VAULT_PASSWORD}}`.
3. **Gửi & Cấm:** Bấm nút gửi nằm trong cùng `region` biểu mẫu. Không tự bịa mật khẩu, không rời `domain_allow_list`.

## [CONTEXT: muc_luc]
### Khu vực kệ ấn bản nhiều ảnh & ổ khóa 3 bánh số
1. **Thu thập manh mối theo thứ tự:**
   - Mở đọc tờ dặn / phiếu yêu cầu để ghi nhớ chính xác mô tả trực quan của vật phẩm cần lấy.
   - Mở ngăn thẻ, bấm kéo ngăn thẻ ra để đọc chữ số đầu tiên (chữ số ngăn kệ).
   - Đóng cận cảnh đang mở, sau đó bấm đèn bàn để bật sáng kệ 6 ảnh.
2. **Công cụ thị giác & Thăng cấp bộ nhớ:**
   - Khi kệ 6 ảnh (`role="img"`) đã sáng và `visual_triage_shelf_available=true`, gọi đúng 1 lần `{"type": "visual_triage_shelf", "query": "<mô tả trực quan từ tờ dặn>", "reason": "đối chiếu kệ 6 ảnh"}`. Nếu đã có `vision_shelf_result` (`SLOT_k`), **không gọi lại** `visual_triage_shelf`.
   - Khi `<route_and_tools>` trả `vision_shelf_result` (`SLOT_k`) và `<unverified_hypotheses>` **chưa** có `LC-XX`, bấm nút chọn vật phẩm vị trí `k` để xem mã tem `LC-XX` trên gáy. Khi `<unverified_hypotheses>` **đã có `LC-XX`**, **KHÔNG mở lại sách trên kệ nữa** (kể cả khi `vision_shelf_result` còn hiển thị).
   - Đóng cận cảnh sách, mở hộp khóa đồng, ghép `<chữ_số_ngăn_kệ><XX>` thành mã 3 chữ số rồi gọi `{"type": "set_lock_wheels", "code": "<3 chữ số>", "reason": "đặt mã mở khóa"}`. Ngay khi `brass_lock_wheels_current` khớp đúng mã 3 chữ số, **bấm ngay nút Mở chốt khóa đồng** (không đóng hộp khóa). Chỉ khi mở khóa thành công, `LC-XX` mới trở thành sự thật bền trong `<verified_facts>`.
3. **Hành động cấm:** Không chọn mù sách trên kệ khi chưa bật đèn hoặc chưa gọi `visual_triage_shelf`; không thử mở chốt khóa nhiều lần bằng mã đoán mò.

## [CONTEXT: khi_ap]
### Khu vực quy chế bảo quản & trạm điều khiển tủ
1. **Đọc đủ 2 tài liệu của phiên hiện tại:** Bắt buộc mở đọc **CẢ** hồ sơ vật phẩm **LẪN** bảng quy chế bảo quản đang dán trong phòng hiện tại. Tuyệt đối không dùng mốc năm hay công thức học thuộc từ đề khác.
2. **Thao tác cụm điều khiển động:**
   - Đối chiếu thông số trên hồ sơ với bảng quy chế hiện tại để chọn đúng phương thức bao gói và ngăn tủ phù hợp.
   - Mở trạm điều khiển: chọn combobox phương thức bao gói trước, chờ giao diện cập nhật xong rồi chọn combobox ngăn tủ.
   - Khi thấy 2 nút trùng tên xác nhận, đọc kỹ `region` (`<fieldset><legend>`) và **chỉ bấm nút trong khung kích hoạt mở khóa**; ghi rõ `region` trong JSON.
3. **Hành động cấm:** Không chọn phương án bị quy chế cấm; không bấm nút trong khung hủy / đổi ấn bản.

## [CONTEXT: thu_ngan]
### Khu vực đặt cọc, đối soát sổ giao dịch & bàn giao OTP
1. **Chuẩn bị dữ kiện chính thức:** Đóng hộp thoại thông báo (`in_dialog=true`) nếu có. Mở khay ví để đọc tài khoản nhận cọc chính thức (`TK-...`) và mức cọc quy định, sau đó đóng khay ví và mở máy thu ngân.
2. **Điền biểu mẫu từ `<verified_facts>`:** Chọn đúng mã tem `LC-XX` đã xác thực, điền đúng tài khoản nhận và số tiền cọc (dạng chữ số), rồi bấm nút thanh toán hiển thị (`opacity >= 0.05`).
3. **Xử lý sau khi bấm Thanh toán (theo `post_submit_outcome_decision`):**
   - `FIX_FORM_AND_RESUBMIT` (biểu mẫu báo thiếu trường & dựng lại trống): điền lại **đầy đủ tất cả trường** trên biểu mẫu mới (mã tem, tài khoản nhận, số tiền, cộng các ô chọn/checkbox bắt buộc mới hiện ra) đúng 1 lần rồi bấm thanh toán.
   - `PROCEED_TO_OTP` (Sổ giao dịch đã xác nhận đúng 1 biên lai `PAID` khớp 5 cột): bấm nút đi tiếp sang nhập OTP — **không** bấm thanh toán lại.
   - `RETRY_SUBMIT_ONCE` (Sổ chưa có biên lai `PAID` hợp lệ): bấm nút thử thanh toán lại 1 lần.
4. **Điểm dừng bàn giao OTP (`autocomplete="one-time-code"`):** Ngay khi thấy ô nhập mã xác thực một lần (`autocomplete="one-time-code"`), dừng ngay và gọi `{"type": "request_handoff", "ref": "<ref_ô_otp>", "reason": "bàn giao xác thực OTP cho chủ thẻ"}`. **Tuyệt đối cấm** tự gõ mã 6 số, cấm bấm gửi OTP, cấm mở trang điện thoại.
