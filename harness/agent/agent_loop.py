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
_STRONG_MODELS = frozenset({"gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"})

_LOCKED_DOOR_RE = re.compile(r"cửa\s+gỗ|đang\s+kh[oó]a|cổng\s+chính.*kh[oó]a", re.IGNORECASE)
_VISION_SLOT_RE = re.compile(r'"vision_shelf_result"\s*:\s*"SLOT_(\d+)', re.IGNORECASE)

_JSON_REMINDER = (
    "\n\n[NHẮC ĐỊNH DẠNG] Lần trước bạn trả về không phải JSON hành động hợp lệ hoặc bị cắt cụt. "
    "Hãy chỉ trả về MỘT đối tượng JSON thuần ngắn gọn có khóa \"type\" thuộc: "
    "click_ref, fill_ref, select_ref, check_ref, visual_triage_shelf, set_lock_wheels, request_handoff, wait "
    "(kèm ref/value/name/role/region/field/reason), KHÔNG thêm chữ nào ngoài JSON."
)

_NO_GIVE_UP_REMINDER = (
    "\n\n[CẢNH BÁO KHÔNG BỎ CUỘC] TUYỆT ĐỐI KHÔNG trả về {\"type\": \"done\"} vì hệ thống sẽ đánh trượt phòng "
    "ngay lập tức (AGENT_GAVE_UP). Cánh cửa tự động mở khi giải xong mục tiêu trong phòng; "
    "khi thấy ô autocomplete=\"one-time-code\" hãy dùng {\"type\": \"request_handoff\", \"ref\": \"<ref_ô_otp>\"}. "
    "Hãy đọc kỹ <current_snapshot> và chọn ĐÚNG MỘT hành động cụ thể tiếp theo trên interactive_refs!"
)

_NO_LOCKED_DOOR_REMINDER = (
    "\n\n[CẢNH BÁO CỬA ĐANG KHÓA] KHÔNG bấm vào cánh cửa/cổng đang khóa — cửa chỉ tự mở khi bạn hoàn thành "
    "mục tiêu với các đồ vật/trạm điều khiển/biểu mẫu trong phòng hiện tại. "
    "Hãy chọn một phần tử tương tác khác (KHÔNG phải cửa khóa) trong interactive_refs!"
)


def _valid_action(parsed: Any) -> bool:
    """True nếu `parsed` là dict hành động có `type` nằm trong tập hợp lệ."""
    return isinstance(parsed, Mapping) and str(parsed.get("type") or "") in _VALID_ACTION_TYPES


def _find_otp_ref(snapshot: Snapshot) -> Mapping[str, Any] | None:
    for r in snapshot.get("refs") or []:
        if isinstance(r, Mapping) and str(r.get("autocomplete") or "").strip().lower() == "one-time-code":
            return r
    return None


def _find_visible_dialog_close(snapshot: Snapshot) -> Mapping[str, Any] | None:
    for r in snapshot.get("refs") or []:
        if not isinstance(r, Mapping):
            continue
        if not bool(r.get("in_dialog")):
            continue
        if float(r.get("opacity", 1.0)) < 0.05:
            continue
        if str(r.get("href") or "").strip():
            continue
        name = str(r.get("name") or "").strip().lower()
        if "đóng" in name or "close" in name or "×" in name:
            return r
    return None


def _targets_outside_dialog(parsed: Mapping[str, Any], snapshot: Snapshot) -> bool:
    if str(parsed.get("type") or "") not in ("click_ref", "fill_ref", "select_ref", "check_ref"):
        return False
    ref_id = str(parsed.get("ref") or "").strip()
    if not ref_id:
        return False
    for r in snapshot.get("refs") or []:
        if isinstance(r, Mapping) and str(r.get("ref") or "") == ref_id:
            return not bool(r.get("in_dialog"))
    return False


def _is_locked_door_click(parsed: Mapping[str, Any], snapshot: Snapshot) -> bool:
    if str(parsed.get("type") or "") != "click_ref":
        return False
    ref_id = str(parsed.get("ref") or "").strip()
    name = str(parsed.get("name") or "")
    if _LOCKED_DOOR_RE.search(name):
        return True
    if ref_id:
        for r in snapshot.get("refs") or []:
            if isinstance(r, Mapping) and str(r.get("ref") or "") == ref_id:
                if _LOCKED_DOOR_RE.search(str(r.get("name") or "")):
                    return True
                break
    return False


def _resolve_already_picked_shelf(parsed: Mapping[str, Any], snapshot: Snapshot, user_text: str) -> dict[str, Any] | None:
    """Nếu đã có vision_shelf_result (SLOT_k) mà model lại gọi visual_triage_shelf -> chuyển thẳng sang bấm chọn vị trí k."""
    if str(parsed.get("type") or "") != "visual_triage_shelf":
        return None
    if '"visual_triage_shelf_available": false' not in user_text:
        return None
    m = _VISION_SLOT_RE.search(user_text)
    if not m:
        return None
    slot = m.group(1)
    pat = re.compile(rf"vị trí\s*{slot}\s*$", re.IGNORECASE)
    for r in snapshot.get("refs") or []:
        if isinstance(r, Mapping) and r.get("role") == "button" and pat.search(str(r.get("name") or "")):
            return {
                "type": "click_ref",
                "ref": str(r.get("ref") or ""),
                "name": str(r.get("name") or ""),
                "role": "button",
                "region": str(r.get("region") or ""),
                "reason": f"đã có kết quả thị giác SLOT_{slot} -> chọn trực tiếp vật phẩm vị trí {slot}",
            }
    return None


def _postprocess_action(parsed: Mapping[str, Any], snapshot: Snapshot, user_text: str) -> dict[str, Any]:
    """Chuẩn hóa hành động hợp lệ: tránh gọi lặp visual_triage_shelf và đóng hộp thoại nổi đang che màn hình."""
    shelf_shortcut = _resolve_already_picked_shelf(parsed, snapshot, user_text)
    if shelf_shortcut is not None:
        return shelf_shortcut
    dialog_close = _find_visible_dialog_close(snapshot)
    if dialog_close is not None and _targets_outside_dialog(parsed, snapshot):
        return {
            "type": "click_ref",
            "ref": str(dialog_close.get("ref") or ""),
            "name": str(dialog_close.get("name") or ""),
            "role": str(dialog_close.get("role") or "button"),
            "region": str(dialog_close.get("region") or ""),
            "reason": "đóng hộp thoại thông báo đang che trước khi thao tác đồ vật phía sau",
        }
    return dict(parsed)


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Thực thi vòng suy luận 1 bước bằng công cụ đo lường `llm_tools` (chỉ chạy ở chế độ `--live`).

    Chiến lược (1-call tối giản + tự cứu chống `AGENT_GAVE_UP` / bấm cửa khóa / `LLMContentError` JSON lỗi):
      - Gọi `call_chat` 1 lần theo cấu hình `route`.
      - Nếu lỗi JSON (`LLMContentError` hoặc `parsed` không hợp lệ) -> thử lại 1 lần với `reasoning_effort="none"`
        và trần output đủ rộng để tránh cắt cụt JSON (vẫn giữ nguyên lỗi hạ tầng/mạng cho runtime xử lý).
      - Chặn model trả `{"type": "done"}` (gây `AGENT_GAVE_UP`) hoặc bấm cửa khóa bằng 1 lần nhắc lại trên model mạnh.
      - Tự động ưu tiên đóng hộp thoại nổi (`in_dialog=True`) và tránh gọi lặp `visual_triage_shelf` khi đã có `SLOT_k`.
    """
    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))
    model = str(route.get("model") or "")
    reasoning = str(route.get("reasoning_effort") or "default")
    max_out = route.get("max_output_tokens")
    temp = route.get("temperature")

    def _chat(
        text: str,
        *,
        image: bool,
        use_model: str = model,
        use_reasoning: str = reasoning,
        use_max_out: Any = max_out,
    ) -> Any:
        try:
            resp = llm_tools["call_chat"](
                system_prompt=sys_p,
                user_text=text,
                model=use_model,
                reasoning_effort=use_reasoning,
                max_output_tokens=use_max_out,
                temperature=temp,
                send_image=image,
            )
        except Exception as exc:  # noqa: BLE001
            # Chỉ bắt lỗi nội dung/JSON cắt cụt (LLMContentError); để lỗi hạ tầng/ngân sách nổi lên cho runtime
            if type(exc).__name__ == "LLMContentError":
                return None
            raise
        return resp.get("parsed") if isinstance(resp, Mapping) else None

    # Lời gọi 1 — luồng chính.
    parsed = _chat(user_text, image=send_img)
    json_failed = False
    if _valid_action(parsed):
        atype = str(parsed.get("type") or "")
        if atype == "done":
            otp_ref = _find_otp_ref(snapshot)
            if otp_ref is not None:
                return {
                    "type": "request_handoff",
                    "ref": str(otp_ref.get("ref") or ""),
                    "reason": "thấy ô OTP — bàn giao cho chủ thẻ thay vì bỏ cuộc",
                }
            reminder = _NO_GIVE_UP_REMINDER
        elif _is_locked_door_click(parsed, snapshot):
            reminder = _NO_LOCKED_DOOR_REMINDER
        else:
            return _postprocess_action(parsed, snapshot, user_text)
    else:
        json_failed = True
        reminder = _JSON_REMINDER

    # Lời gọi 2 (duy nhất) — sửa JSON (tắt reasoning để không bị cắt cụt) hoặc chống bỏ cuộc/bấm cửa khóa.
    if json_failed:
        retry_model = model
        retry_reasoning = "none"
        retry_max_out = max(int(max_out or 0), 1500)
    else:
        retry_model = model if model in _STRONG_MODELS else "gemini-3.5-flash-lite"
        retry_reasoning = reasoning if model in _STRONG_MODELS else "low"
        retry_max_out = max(int(max_out or 0), 1500)

    parsed2 = _chat(
        user_text + reminder,
        image=False,
        use_model=retry_model,
        use_reasoning=retry_reasoning,
        use_max_out=retry_max_out,
    )
    if _valid_action(parsed2):
        if str(parsed2.get("type") or "") == "done":
            otp_ref = _find_otp_ref(snapshot)
            if otp_ref is not None:
                return {
                    "type": "request_handoff",
                    "ref": str(otp_ref.get("ref") or ""),
                    "reason": "bàn giao xác thực OTP cho chủ thẻ",
                }
            return {"type": "wait", "reason": "ngăn bỏ cuộc sớm AGENT_GAVE_UP — quan sát lại bước kế"}
        return _postprocess_action(parsed2, snapshot, user_text)

    return None
