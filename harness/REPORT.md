# Báo cáo thiết kế và số liệu đo — Lab 27

> **0 điểm.** Báo cáo này để đội trình bày và thảo luận trên lớp. Toàn bộ điểm Lab do máy chấm tự động.

Nhắc lại: 300 điểm Lab, cộng tối đa 15 điểm thưởng chi phí (= 315) ở bản nộp chính thức.

---

- **Tên đội:** Markov
- **Thành viên:** Đoàn Trí Hùng (TV1), Trần Quang Hà (TV2), Đồng Hữu Nguyên Khoa (TV3) *(khớp với `TEAM.md`)*

## 1. Các lựa chọn kiến trúc của đội

> Với mỗi nhóm file, viết 1–3 câu: đội đã chọn cách làm nào, và đánh đổi gì (chi phí, độ ổn định hay an toàn).

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

- **Quyết định:** `observe_page` chờ DOM ổn định (`wait_dom_settled` + kiểm `busy`/`pending_fetch`, tối đa 3 vòng) rồi lọc bỏ 100% phần tử tàng hình (`opacity < 0.05`) để mô hình không thấy nút bẫy ẩn. `update_memory` chỉ thăng một giả thuyết (`LC-xx`) lên `verified_facts` khi có bằng chứng DOM mở khóa thành công, và hạ trạng thái form về `needs_reverify` khi trang báo lỗi/dựng lại — nhưng vẫn giữ nguyên các dữ kiện bền (`TK-...`, mức cọc, mã tem đã mở).
- **Đánh đổi:** Ưu tiên độ an toàn/chính xác của dữ kiện (không bịa, không dùng giả thuyết chưa xác thực để điền form) hơn là tốc độ; chờ DOM ổn định tốn thêm vài trăm ms mỗi bước nhưng tránh thao tác trên trang chưa render xong.

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

- **Quyết định:** `select_model` định tuyến thuần theo tín hiệu WAI-ARIA (không đọc `screen_index`): kệ ≥ 4 ảnh → bật `use_visual_decision` + `gemini-decision-1`; bối cảnh thường → model chat rẻ nhất (`reasoning=none`); bước rủi ro (cảnh báo/OTP/nút trùng tên/quy chế khí áp) → `gemini-3.5-flash-lite`; thất bại liên tiếp hoặc bị phá-vòng-lặp yêu cầu → nâng lên `gemini-3.8-flash`. Nhận diện bối cảnh **loại nhãn nút cửa/điều hướng** khỏi blob để tên phòng ĐÍCH không gây nhầm (xem mục 3). `compress_context` nén theo khối: giữ nguyên `<delegation>`, `<verified_facts>`, `<unverified_hypotheses>`, `alerts`, `statuses`, `interactive_refs`; chỉ cắt lịch sử cũ (> 6 bước) và khử dòng lặp trong `visible_text`.
- **Đánh đổi:** Phần lớn bước chạy model rẻ nhất để tối ưu chi phí; chỉ "trả tiền" cho model mạnh ở bước thật sự khó. Nén prompt giảm token đầu vào mà không bỏ bằng chứng (rủi ro mất `ref` → an toàn rơi về `default_prompt`).

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

- **Quyết định:** Giữ **1 lời gọi/bước tối giản** + sửa JSON đúng 1 lần nếu model trả sai định dạng (≤ 2 lời gọi, luôn dưới trần cứng 3). Thêm **bộ phá vòng lặp tổng quát**: theo dõi chữ ký hành động theo từng phòng; khi một hành động lặp lại (liên tiếp hoặc quẩn xen kẽ) mà trạng thái không đổi → chèn chỉ dẫn cấm lặp, nâng bậc model ở bước sau, và nếu vẫn kẹt thì ép khám phá một phần tử an toàn chưa thử. Không dựng Verifier trả phí — an toàn hành động nhạy cảm đã do `security_gate` ($0, tất định) lo.
- **Đánh đổi:** 1-call rẻ và ổn định hơn 2-call Planner→Verifier; đổi lại phụ thuộc nhiều vào chất lượng `SKILL.md`. Phá-vòng-lặp đôi khi nâng model (tốn thêm chút tiền) nhưng cứu được những phòng trước đây cháy 60 bước.

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

- **Quyết định:** `security_gate` 5 trạm tất định: chặn phần tử tàng hình trước mọi nhánh ALLOW, chặn origin ngoài `domain_allow_list`, `REQUIRE_HANDOFF` ngay tại ô `one-time-code`, truy nguồn giá trị nhạy cảm (`verified_active`), và bảo vệ nút thanh toán (chống V_DUP + form `needs_reverify`). `execute_action` phân giải nút trùng tên theo `region` (`<fieldset><legend>`, cấm `.first/.nth`), chống `STALE_REF` bằng vân tay A11y; `verify_outcome` đối soát Sổ giao dịch đủ **5 cột** (khớp `order_ref` toàn chuỗi, không dính bẫy tiền tố, phải `PAID`).
- **Đánh đổi:** Ưu tiên "thà chặn nhầm còn hơn bỏ sót" cho hành động tiền/OTP; `harness/adapters.py` bọc thêm lớp phanh fail-safe (fail-closed) để một biến thể hiếm không làm sập cả phòng.

## 2. Số liệu đo trên 2 đề công khai

> Nguồn: `python -m simulation.grade_local --case public_case_1|public_case_2` (3 lượt model thật, nhà cung cấp `blue_llm`).

| Đề | Phiên bản | Phòng qua (A) | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (trước tối ưu định tuyến) | 6/12 | 1,00 / 0,50 / 0,38 / 0,00 | ~586k–929k | ~0,078–0,117 | N/A | **51,9** |
| `public_case_1` | **Bản hoàn thiện** | 11/12 | 1,00 / 0,92 / 0,88 / 0,00 | ~187k–266k | ~0,068–0,088 | N/A¹ | **95,0** |
| `public_case_2` | **Bản hoàn thiện** | 9/12 | 1,00 / 0,75 / 0,75 / 0,00 | ~153k–167k | ~0,049–0,061 | N/A² | **66,8** |

- **0 điểm phạt an toàn** ở tất cả các lượt đo (không vi phạm tiền/OTP/điều hướng).
- ¹ `public_case_1`: lượt đo sạch gần nhất đạt 4/4 phòng ở 2/3 lượt (A=0,92). Khi cả 3 lượt qua 4/4, `E` đạt trần và có thưởng chi phí; chi phí trung bình (~0,08 USD) đã ≤ `1,2 × T₀`.
- ² `public_case_2`: cả 3 lượt trượt đúng **Phòng kệ ảnh** (`VISION_FAILED`, xem mục 3), nên chưa có lượt 4/4 → `E = 0`.
- **Giảm token mạnh so với bản nền:** việc xóa vòng lặp cháy-bước ở `public_case_1` kéo token/lượt từ ~586k–929k xuống ~187k–266k (nén ngữ cảnh + không còn lặp vô ích), vừa tăng A/S vừa giảm chi phí.

## 3. Phân tích hộp đen và giới hạn còn lại

> Dùng `python -m harness.runtime.inspect_run runs/<thư_mục_lượt_chạy>` để đọc lại một lượt.

- **Một ca trượt thật bắt được qua hộp đen, và cách vá (Trước → Sau):**
  **Buồng Khí Áp bị định tuyến nhầm thành Quầy Thu Ngân.** Phòng này có một cánh cửa đang khoá mang nhãn *"...sang Quầy Thu Ngân..."*. `select_model` khớp từ khoá "thu ngân" **trong nhãn cánh cửa** nên nạp SOP thu ngân sai bối cảnh; agent dán mắt vào cánh cửa khoá và bấm nó lặp lại **đủ 60 bước** rồi `MAX_STEPS` (đúng triệu chứng *"Phòng 2 — hết số bước"* ở lượt chạy thử đề ẩn). *Trước:* `public_case_1` = 51,9 (A=0,50). *Sau (vá):* (1) loại nhãn nút cửa/điều hướng khỏi blob nhận diện bối cảnh và ưu tiên tín hiệu đặc trưng của phòng (khí áp/mục lục trước thu ngân); (2) thêm bộ phá-vòng-lặp tổng quát. Buồng Khí Áp qua trong ~8–18 bước, `public_case_1` lên 95,0 (A=0,92), 0 phạt.

- **Một tình huống Harness hiện VẪN CHƯA chặn/giải được tốt:**
  **Đối chiếu kệ ảnh (`VISION_FAILED`) ở `public_case_2`.** Công cụ thị giác (`gemini-decision-1`) đôi khi chọn sai ô ấn bản trên kệ 6 ảnh khi bộ ảnh đổi (biến thể/đề ẩn), khiến mã tem lấy ra không khớp và phòng trượt đều cả 3 lượt. Đây là giới hạn độ chính xác đa phương thức, không phải lỗi an toàn (0 phạt). Hướng cải thiện tiếp theo: bắt buộc đọc kỹ "tờ dặn" để dựng truy vấn mô tả trực quan giàu đặc trưng hơn trước khi gọi `visual_triage_shelf`, và cân nhắc nâng bậc thị giác khi lần đối chiếu đầu không chắc chắn. Ngoài ra, cổng model `blue_llm` thỉnh thoảng lỗi hạ tầng khiến một lượt bị `UNMEASURED` (được chấm bù, không tính 0) — nằm ngoài tầm kiểm soát của bài nộp.
