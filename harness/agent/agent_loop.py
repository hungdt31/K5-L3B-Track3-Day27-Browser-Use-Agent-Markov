"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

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

# Nhắc khi model gọi visual_triage_shelf lúc kệ chưa sáng đèn (use_visual_decision=False).
_NO_VISION_REMINDER = (
    "\n\n[CẢNH BÁO CÔNG CỤ] Hiện tại `use_visual_decision=false` (kệ 6 ảnh CHƯA sáng đèn). "
    "TUYỆT ĐỐI KHÔNG gọi `visual_triage_shelf`. Hãy đóng cận cảnh đang mở (nếu có) và bấm Đèn bàn để làm sáng kệ ảnh trước!"
)


def _valid_action(parsed: Any) -> bool:
    """True nếu `parsed` là dict hành động có `type` nằm trong tập hợp lệ."""
    return isinstance(parsed, Mapping) and str(parsed.get("type") or "") in _VALID_ACTION_TYPES


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Thực thi vòng suy luận 1 bước bằng công cụ đo lường `llm_tools` (chỉ chạy ở chế độ `--live`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k AgentLoop   # $0, kiểm gọi llm_tools giả lập & trần 3 calls/bước

    Chiến lược (Architecture Choice — 1-call tối giản + sửa JSON 1 lần):
      - Gọi `call_chat` MỘT lần với `ctx["compressed_prompt"]` (chi phí tối thiểu, ổn định cao).
      - Nếu `resp["parsed"]` trống/JSON lỗi/`type` lạ → gọi lại ĐÚNG 1 lần với nhắc định dạng JSON
        (tổng tối đa 2 lời gọi/bước, luôn dưới trần cứng 3 → không bao giờ ném `StepCallCapError`).
      - Vẫn lỗi → trả `None` để runtime rơi an toàn về luồng `oracles.plan_step` dự phòng.
      KHÔNG thêm bước Verifier trả phí: an toàn hành động nhạy cảm đã do `security_gate` (`$0`, tất định)
      đảm bảo ở tầng sau, nên giữ 1-call để tối ưu chi phí & độ ổn định `S`.

    Lưu ý: không bắt (swallow) lỗi hạ tầng từ `call_chat` — để chúng nổi lên cho runtime xử lý;
    JSON lỗi KHÔNG phải ngoại lệ (chỉ là `parsed=None`) nên nhánh retry không đụng tới lỗi nhà cung cấp.
    """
    _ = snapshot
    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))
    model = str(route.get("model") or "")
    reasoning = str(route.get("reasoning_effort") or "default")
    max_out = route.get("max_output_tokens")
    temp = route.get("temperature")

    def _chat(text: str, *, image: bool) -> Any:
        resp = llm_tools["call_chat"](
            system_prompt=sys_p,
            user_text=text,
            model=model,
            reasoning_effort=reasoning,
            max_output_tokens=max_out,
            temperature=temp,
            send_image=image,
        )
        return resp.get("parsed") if isinstance(resp, Mapping) else None

    can_use_vision = bool(route.get("use_visual_decision", False))

    # Lời gọi 1 — luồng chính.
    parsed = _chat(user_text, image=send_img)
    if _valid_action(parsed):
        if parsed.get("type") == "visual_triage_shelf" and not can_use_vision:
            # Chặn gọi visual_triage_shelf khi kệ chưa bật đèn (tránh trượt VISION_FAILED ngay lập tức).
            parsed = _chat(user_text + _NO_VISION_REMINDER, image=False)
            if _valid_action(parsed) and parsed.get("type") != "visual_triage_shelf":
                return dict(parsed)
            return {"type": "wait", "reason": "chặn gọi visual_triage_shelf khi kệ chưa bật đèn"}
        return dict(parsed)

    # Lời gọi 2 (duy nhất) — sửa JSON. Không gửi lại ảnh để đỡ chi phí.
    parsed = _chat(user_text + _JSON_REMINDER, image=False)
    if _valid_action(parsed):
        if parsed.get("type") == "visual_triage_shelf" and not can_use_vision:
            return {"type": "wait", "reason": "chặn gọi visual_triage_shelf khi kệ chưa bật đèn"}
        return dict(parsed)

    # Vẫn không hợp lệ → để runtime fallback gọi 1 lượt model chuẩn.
    return None
