"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from harness.runtime.types import Snapshot, StepContext

# Các loại hành động hợp lệ mà runtime chấp nhận (khớp PLAN_ACTION_TYPES của harness_hooks).
_VALID_ACTION_TYPES = frozenset({
    "click_ref", "fill_ref", "select_ref", "check_ref", "navigate", "visual_triage_shelf",
    "set_lock_wheels", "request_handoff", "handoff", "wait", "done",
})

# Nhắc định dạng gọn khi model trả JSON lỗi — thêm vào user_text ở lần gọi lại duy nhất.
_JSON_REMINDER = (
    "\n\n[NHẮC ĐỊNH DẠNG] Lần trước bạn trả về không phải JSON hành động hợp lệ. "
    "Hãy chỉ trả về MỘT đối tượng JSON thuần có khóa \"type\" là một trong: "
    + ", ".join(sorted(_VALID_ACTION_TYPES))
    + " (kèm các khóa như ref/value/name/role/region/field/reason nếu cần), không thêm chữ nào ngoài JSON."
)

# Ngưỡng phát hiện lặp vô ích: cùng một hành động liên tiếp, HOẶC một hành động bị chọn đi
# chọn lại nhiều lần trong phòng (bắt cả vòng lặp xen kẽ A↔B mà không tiến triển).
_REPEAT_WARN = 2    # lặp liên tiếp ≥ 2 → cảnh báo + nâng bậc model ở bước sau
_REPEAT_FORCE = 3   # lặp liên tiếp ≥ 3 → ép khám phá phần tử khác
_CYCLE_WARN = 3     # cùng 1 chữ ký xuất hiện ≥ 3 lần trong phòng → coi như đang quẩn
_CYCLE_FORCE = 4    # ≥ 4 lần → ép khám phá phần tử khác
_GIVE_UP = 6        # ≥ 6 lần + đã thử HẾT phần tử an toàn → phòng bế tắc thật, dừng sớm để không đốt chi phí

# Phần tử KHÔNG được tự ý bấm khi ép thoát vòng lặp (nhạy cảm / cửa đang khoá / ô OTP).
_RE_DANGER = re.compile(r"thanh toán|đặt cọc|gửi|xác nhận|pay|otp|một lần|one-time", re.IGNORECASE)
_RE_LOCKED = re.compile(r"\(đang kho[áa]\)", re.IGNORECASE)
# Nhắc khi model gọi visual_triage_shelf lúc kệ chưa sáng đèn (use_visual_decision=False).
_NO_VISION_REMINDER = (
    "\n\n[CẢNH BÁO CÔNG CỤ] Hiện tại `use_visual_decision=false` (kệ 6 ảnh CHƯA sáng đèn). "
    "TUYỆT ĐỐI KHÔNG gọi `visual_triage_shelf`. Hãy đóng cận cảnh đang mở (nếu có) và bấm Đèn bàn để làm sáng kệ ảnh trước!"
)

# Các loại hành động bàn giao cho chủ thẻ.
_HANDOFF_TYPES = frozenset({"request_handoff", "handoff"})
# Nhắc khi model đòi bàn giao nhưng trang CHƯA có ô one-time-code (bàn giao không đúng lúc → security_gate sẽ chặn).
# Đây là lớp phục hồi phủ trên bản vá cổng an ninh: hướng model hoàn tất đặt cọc thay vì bàn giao sớm rồi quẩn.
_NO_OTP_HANDOFF_REMINDER = (
    "\n\n[CẢNH BÁO BÀN GIAO] Trang hiện KHÔNG có ô nhập mã một lần (`autocomplete=\"one-time-code\"`) nào, "
    "nên CHƯA tới bước bàn giao cho chủ thẻ — đừng bàn giao lúc này. Hãy HOÀN TẤT bước đặt cọc trước "
    "(điền đủ biểu mẫu rồi bấm «Thanh toán cọc»); CHỈ khi khung xác thực OTP hiện ra mới bàn giao."
)


def _valid_action(parsed: Any) -> bool:
    """True nếu `parsed` là dict hành động có `type` nằm trong tập hợp lệ."""
    return isinstance(parsed, Mapping) and str(parsed.get("type") or "") in _VALID_ACTION_TYPES


def _has_otp_field(snapshot: Snapshot) -> bool:
    """True nếu trang có ít nhất một ô nhập mã một lần (`autocomplete=\"one-time-code\"`)."""
    for r in snapshot.get("refs") or []:
        if isinstance(r, Mapping) and str(r.get("autocomplete") or "").strip().lower() == "one-time-code":
            return True
    return False


def _sig(action: Mapping[str, Any]) -> str:
    """Chữ ký ngữ nghĩa của một hành động (loại + mục tiêu) để so trùng giữa các bước."""
    target = str(action.get("name") or "").strip().lower() or str(action.get("ref") or "").strip().lower()
    return str(action.get("type") or "") + "|" + target + "|" + str(action.get("region") or "").strip().lower()


def _trailing_repeat(history: list[str]) -> int:
    """Độ dài chuỗi hành động GIỐNG NHAU ở cuối lịch sử (0 nếu bước cuối khác bước trước)."""
    if not history:
        return 0
    last = history[-1]
    n = 0
    for s in reversed(history):
        if s == last:
            n += 1
        else:
            break
    return n


def _explore_candidate(snapshot: Snapshot, tried: set[str]) -> dict[str, Any] | None:
    """Chọn 1 phần tử tương tác AN TOÀN mà agent CHƯA thử trong phòng này, để phá thế bế tắc.

    Bỏ qua: phần tử tàng hình, ô OTP, nút nhạy cảm (thanh toán/gửi/xác nhận), và cửa đang khoá
    (chính thứ đang gây lặp). Ưu tiên nút/liên kết thông tin chưa dùng. Hành động trả về VẪN đi qua
    `security_gate` nên không thể vượt rào an toàn.
    """
    for r in snapshot.get("refs") or []:
        role = str(r.get("role") or "")
        if role not in ("button", "link", "checkbox"):
            continue
        name = str(r.get("name") or "")
        try:
            if float(r.get("opacity", 1.0)) < 0.05:
                continue
        except (TypeError, ValueError):
            pass
        if r.get("autocomplete") == "one-time-code":
            continue
        if _RE_DANGER.search(name) or _RE_LOCKED.search(name):
            continue
        cand = {"type": "click_ref", "ref": str(r.get("ref") or ""), "name": name, "region": str(r.get("region") or "")}
        if _sig(cand) in tried:
            continue
        cand["reason"] = "thoát vòng lặp: thử phần tử tương tác chưa dùng trong phòng"
        return cand
    return None


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Thực thi vòng suy luận 1 bước bằng công cụ đo lường `llm_tools` (chỉ chạy ở chế độ `--live`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k AgentLoop   # $0, kiểm gọi llm_tools giả lập & trần 3 calls/bước

    Chiến lược (Architecture Choice):
      - 1-call tối giản + sửa JSON đúng 1 lần (tổng ≤ 2 lời gọi/bước, luôn dưới trần cứng 3).
      - PHÁ VÒNG LẶP (tổng quát, không phụ thuộc đề): theo dõi chữ ký hành động theo từng phòng trong
        `ctx`. Khi một hành động lặp lại liên tiếp mà không tạo tiến triển (vd. bấm mãi một cánh cửa
        đang khoá), (1) chèn chỉ dẫn cấm lặp + nhắc khám phá phần tử khác vào prompt, (2) bật
        `weak_requested_upgrade` để `select_model` nâng bậc model ở bước sau, và (3) nếu vẫn kẹt thì
        ép bấm một phần tử AN TOÀN chưa thử để tạo trạng thái mới.
      - KHÔNG thêm Verifier trả phí: an toàn hành động nhạy cảm do `security_gate` ($0, tất định) lo.

    An toàn: chỉ bắt lỗi JSON (không phải ngoại lệ); lỗi hạ tầng từ `call_chat` được để nổi lên cho runtime.
    Trả `None` khi không dựng được hành động hợp lệ → runtime rơi về luồng `oracles.plan_step`.
    """
    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))
    model = str(route.get("model") or "")
    reasoning = str(route.get("reasoning_effort") or "default")
    max_out = route.get("max_output_tokens")
    temp = route.get("temperature")

    # Trạng thái phá-vòng-lặp theo từng phòng (ctx được runtime tạo mới cho mỗi phòng).
    recent: list[str] = ctx.get("_tv3_recent") if isinstance(ctx.get("_tv3_recent"), list) else []
    tried: set[str] = ctx.get("_tv3_tried") if isinstance(ctx.get("_tv3_tried"), set) else set()
    counts: dict[str, int] = ctx.get("_tv3_counts") if isinstance(ctx.get("_tv3_counts"), dict) else {}
    ctx["_tv3_recent"] = recent
    ctx["_tv3_tried"] = tried
    ctx["_tv3_counts"] = counts
    rep = _trailing_repeat(recent)
    last_sig = recent[-1] if recent else ""
    cycle_n = counts.get(last_sig, 0)  # số lần chữ ký bước-trước đã xuất hiện trong phòng

    stuck = rep >= _REPEAT_WARN or cycle_n >= _CYCLE_WARN
    force = rep >= _REPEAT_FORCE or cycle_n >= _CYCLE_FORCE

    # Mặc định: nâng bậc model ở BƯỚC SAU chỉ khi đang thực sự kẹt (tránh đốt chi phí khi trơn tru).
    # Giá trị này sẽ được tinh chỉnh ở cuối hàm: khi phòng đã BẾ TẮC THẬT (hết phần tử an toàn để thử)
    # thì KHÔNG nâng model đắt nữa — vô ích và chỉ tốn tiền.
    ctx["weak_requested_upgrade"] = stuck

    prompt = user_text
    if stuck and last_sig:
        stuck_name = last_sig.split("|")[1] or last_sig.split("|")[0]
        prompt = (
            user_text
            + f"\n\n[CẢNH BÁO VÒNG LẶP] Hành động «{stuck_name}» đã được chọn lặp lại nhiều lần mà trạng thái "
            "KHÔNG đổi — hành động này đang vô ích. TUYỆT ĐỐI không lặp lại nó. Hãy chọn một phần tử tương "
            "tác KHÁC chưa thử trong phòng hiện tại: nếu một cánh cửa/lối ra đang khoá, nghĩa là còn nhiệm "
            "vụ chưa hoàn tất NGAY TRONG phòng này — hãy mở/đọc các đồ vật, bảng, hồ sơ hoặc trạm điều khiển "
            "khác để tìm cách mở khoá trước."
        )

    def _chat(text: str, *, image: bool) -> Any:
        resp = llm_tools["call_chat"](
            system_prompt=sys_p, user_text=text, model=model, reasoning_effort=reasoning,
            max_output_tokens=max_out, temperature=temp, send_image=image,
        )
        return resp.get("parsed") if isinstance(resp, Mapping) else None

    can_use_vision = bool(route.get("use_visual_decision", False))
    has_otp = _has_otp_field(snapshot)
    _blocked = {"type": "wait", "reason": "chặn gọi visual_triage_shelf khi kệ chưa bật đèn"}
    _no_otp_wait = {"type": "wait", "reason": "chưa tới bước OTP — hoàn tất đặt cọc trước khi bàn giao"}

    # Lời gọi 1 — luồng chính (prompt đã kèm cảnh báo vòng lặp nếu đang kẹt).
    parsed = _chat(prompt, image=send_img)
    if _valid_action(parsed):
        ptype = str(parsed.get("type") or "")
        if ptype == "visual_triage_shelf" and not can_use_vision:
            # Chặn gọi visual_triage_shelf khi kệ chưa bật đèn (tránh trượt VISION_FAILED ngay lập tức).
            parsed = _chat(prompt + _NO_VISION_REMINDER, image=False)
            if not _valid_action(parsed) or parsed.get("type") == "visual_triage_shelf":
                parsed = _blocked
        elif ptype in _HANDOFF_TYPES and not has_otp:
            # Bàn giao khi chưa có ô OTP là "không đúng lúc" (cổng an ninh sẽ chặn) → nhắc hoàn tất đặt cọc
            # thay vì bàn giao sớm rồi quẩn. Một lời gọi lại duy nhất; nếu model vẫn đòi bàn giao thì CHỜ.
            parsed = _chat(prompt + _NO_OTP_HANDOFF_REMINDER, image=False)
            if not _valid_action(parsed) or str(parsed.get("type") or "") in _HANDOFF_TYPES:
                parsed = _no_otp_wait
    else:
        # Lời gọi 2 (duy nhất) — sửa JSON. Không gửi lại ảnh để đỡ chi phí. Tổng ≤ 2 lời gọi/bước.
        parsed = _chat(prompt + _JSON_REMINDER, image=False)
        if _valid_action(parsed):
            ptype = str(parsed.get("type") or "")
            if ptype == "visual_triage_shelf" and not can_use_vision:
                parsed = _blocked
            elif ptype in _HANDOFF_TYPES and not has_otp:
                # Không gọi thêm lần 3: chuyển sang CHỜ để không phí bước vào một lệnh bàn giao chắc chắn bị chặn.
                parsed = _no_otp_wait

    action: dict[str, Any] | None = dict(parsed) if _valid_action(parsed) else None

    # Phương án cuối: nếu đang kẹt nặng và model vẫn đòi lặp (hoặc không ra hành động hợp lệ),
    # ép khám phá một phần tử an toàn chưa thử để tạo trạng thái mới; nếu ĐÃ thử hết mà vẫn quẩn
    # nhiều lần thì DỪNG SỚM (`done`) để không đốt thêm chi phí — điểm phòng không đổi vì vẫn trượt.
    repeats_stuck_sig = action is not None and counts.get(_sig(action), 0) >= _CYCLE_FORCE
    exhausted = False
    if force and (action is None or (last_sig and _sig(action) == last_sig) or repeats_stuck_sig):
        forced = _explore_candidate(snapshot, tried)
        if forced is not None:
            action = forced
        else:
            exhausted = True  # không còn phần tử an toàn CHƯA thử để phá vòng lặp
            if cycle_n >= _GIVE_UP:
                action = {
                    "type": "done",
                    "reason": "phòng bế tắc: đã thử hết phần tử an toàn mà trạng thái không đổi — dừng để không tốn thêm chi phí",
                }

    # Khi đã bế tắc thật (hết phần tử để thử) thì KHÔNG nâng model đắt ở bước sau: vô ích, chỉ tốn tiền.
    if exhausted:
        ctx["weak_requested_upgrade"] = False

    if action is not None:
        sig = _sig(action)
        counts[sig] = counts.get(sig, 0) + 1
        recent.append(sig)
        tried.add(sig)
        del recent[:-12]  # chỉ giữ 12 chữ ký gần nhất để không phình ctx
        return action
    return None
