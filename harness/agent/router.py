"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Mapping, Sequence

from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import ModelRoute, Snapshot, StepContext

# Các mẫu nhận diện bối cảnh theo cấu trúc & nhãn WAI-ARIA (tuyệt đối KHÔNG dùng screen_index)
_RE_DOOR_REF = re.compile(r"cửa\s+gỗ|cửa\s+kính|đang\s+kh[oó]a|cổng\s+chính.*kh[oó]a", re.IGNORECASE)
_RE_THU_NGAN = re.compile(
    r"thu ngân|khay ví|sổ giao dịch|đặt cọc|thanh toán|tài khoản nhận|biên lai|mã tem|nguồn ví|cam kết|otp",
    re.IGNORECASE,
)
_RE_MUC_LUC = re.compile(
    r"bánh số|mở chốt|kh[oó]a đồng|ngăn thẻ|tờ dặn|đèn |giá trưng bày|kệ sách|vị trí \d|cận cảnh ấn bản",
    re.IGNORECASE,
)
_RE_KHI_AP = re.compile(
    r"hồ sơ|quy chế|khí áp|bao gói|ngăn tủ|trạm điều khiển|ẩm kế",
    re.IGNORECASE,
)
_RE_TIEN_SANH = re.compile(
    r"trạm kiểm thẻ|đăng nhập|phiếu hẹn|mã thành viên|số thẻ|bạn đọc",
    re.IGNORECASE,
)


def _has_duplicate_buttons(refs: Sequence[Mapping[str, Any]]) -> bool:
    """Kiểm tra có >= 2 nút trùng (role, name) cần phân giải theo <fieldset><legend> hay không."""
    counts = Counter(
        (str(r.get("role") or ""), str(r.get("name") or "").strip())
        for r in refs
        if r.get("role") == "button" and str(r.get("name") or "").strip()
    )
    return any(c >= 2 for c in counts.values())


def _recent_repeat_count(ctx: StepContext) -> int:
    """Đếm số lần lặp lại cùng 1 hành động (`A, A`) hoặc luân phiên 2 nhịp (`A, B, A, B`) gần nhất trong phòng."""
    mem = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    prog = mem.get("progress_log") if isinstance(mem.get("progress_log"), Mapping) else {}
    log = list(prog.get("tried_actions_log") or mem.get("tried_actions_log") or [])
    if len(log) < 2:
        return 0
    last = log[-1]
    if not isinstance(last, Mapping):
        return 0
    last_room = str(last.get("room") or "")
    room_fps: list[str] = []
    for entry in reversed(log):
        if not isinstance(entry, Mapping) or str(entry.get("room") or "") != last_room:
            break
        if "bánh số" in str(entry.get("name") or "").lower():
            continue
        fp = str(entry.get("fingerprint") or "").strip()
        if fp:
            room_fps.append(fp)
        if len(room_fps) >= 8:
            break
    if len(room_fps) < 2:
        return 0
    # Chu kỳ 1: A, A, A...
    c1 = 1
    for fp in room_fps[1:]:
        if fp == room_fps[0]:
            c1 += 1
        else:
            break
    # Chu kỳ 2: A, B, A, B...
    c2 = 0
    if len(room_fps) >= 4 and room_fps[0] == room_fps[2] and room_fps[1] == room_fps[3]:
        c2 = 2
        if len(room_fps) >= 6 and room_fps[0] == room_fps[4] and room_fps[1] == room_fps[5]:
            c2 = 3
    return max(c1, c2)


def _muc_luc_ready_to_unlock(ctx: StepContext, refs: Sequence[Mapping[str, Any]]) -> bool:
    """True khi đang ở màn khóa đồng (đã có nút mở chốt hoặc đã gom đủ drawer_digit + candidate_stamp)."""
    if any(re.search(r"mở\s*chốt", str(r.get("name") or ""), re.IGNORECASE) for r in refs):
        return True
    mem = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    vf = mem.get("verified_facts") if isinstance(mem.get("verified_facts"), Mapping) else {}
    uh = mem.get("unverified_hypotheses")
    has_digit = "drawer_digit" in vf or bool(mem.get("drawer_digit"))
    has_cand = (
        any(isinstance(x, Mapping) and x.get("key") == "candidate_stamp" for x in uh)
        if isinstance(uh, list)
        else (isinstance(uh, Mapping) and "candidate_stamp" in uh)
    )
    return bool(has_digit and has_cand)


def _clean_non_door_text(text: str) -> str:
    """Loại bỏ các dòng mô tả cửa khóa sang phòng tiếp theo để tránh nhận nhầm tên phòng kế."""
    kept = [ln for ln in text.splitlines() if not _RE_DOOR_REF.search(ln)]
    return "\n".join(kept)[:1200]


def _detect_context_id(
    snapshot: Snapshot,
    refs: Sequence[Mapping[str, Any]],
    *,
    has_visual_shelf: bool,
    has_otp_input: bool,
    has_dup_buttons: bool,
    submit_count: int,
) -> str | None:
    """Xác định khối `context_id` trong `harness/SKILL.md` thuần từ tín hiệu WAI-ARIA trên trang."""
    if has_visual_shelf:
        return "muc_luc"
    if has_otp_input or submit_count > 0:
        return "thu_ngan"
    if any(r.get("in_dialog") for r in refs):
        return "thu_ngan"
    if any(r.get("input_type") == "password" for r in refs):
        return "tien_sanh"

    has_checkbox = any(r.get("role") == "checkbox" for r in refs)
    has_combobox = any(r.get("role") == "combobox" for r in refs)
    if has_dup_buttons and has_combobox:
        return "khi_ap"

    non_door_refs = [r for r in refs if not _RE_DOOR_REF.search(str(r.get("name") or ""))]
    ref_blob = " ".join(
        [
            *(str(r.get("name") or "") for r in non_door_refs),
            *(str(r.get("region") or "") for r in non_door_refs if str(r.get("region") or "") != "Căn phòng"),
        ]
    )
    text_blob = _clean_non_door_text(str(snapshot.get("text") or ""))

    for blob in (ref_blob, text_blob):
        if not blob.strip():
            continue
        if _RE_KHI_AP.search(blob):
            return "khi_ap"
        if _RE_MUC_LUC.search(blob):
            return "muc_luc"
        if _RE_THU_NGAN.search(blob) or (has_checkbox and has_combobox):
            return "thu_ngan"
        if _RE_TIEN_SANH.search(blob):
            return "tien_sanh"
    return None


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    """Chọn model Gemini từ `harness/runtime/config/models_allowed.json`, khối `context_id` và cờ thị giác `use_visual_decision`.

    Lưu ý: `output_tokens` bao gồm cả `reasoning_tokens` nên luôn cấp trần `max_output_tokens` đủ rộng (>= 1500
    khi `reasoning_effort="low"`, >= 2200 khi `"medium"`) để tuyệt đối không bị cắt cụt JSON.
    """
    refs = snapshot.get("refs") or []
    img_refs = [r for r in refs if r.get("role") == "img"]
    has_visual_shelf = len(img_refs) >= 4
    has_alert = bool(snapshot.get("alerts"))
    has_aria_invalid = any(bool(r.get("aria_invalid")) for r in refs)
    has_otp_input = any(r.get("autocomplete") == "one-time-code" for r in refs)
    has_dup_buttons = _has_duplicate_buttons(refs)
    has_combobox = any(r.get("role") == "combobox" for r in refs)
    failures = int(ctx.get("consecutive_failures") or 0)
    submit_count = int(ctx.get("submit_count") or 0)
    upgrade_requested = bool(ctx.get("weak_requested_upgrade"))
    repeats = _recent_repeat_count(ctx)

    context_id = _detect_context_id(
        snapshot,
        refs,
        has_visual_shelf=has_visual_shelf,
        has_otp_input=has_otp_input,
        has_dup_buttons=has_dup_buttons,
        submit_count=submit_count,
    )

    # 1. Kệ nhiều ảnh thiếu mô tả chữ -> bật công cụ thị giác gemini-decision-1
    if has_visual_shelf:
        escalate_strong = failures >= 2 or repeats >= 2
        unlock_phase = _muc_luc_ready_to_unlock(ctx, refs)
        if escalate_strong:
            m_id, eff, max_out = "gemini-3.5-flash-lite", "low", 1500
        elif unlock_phase:
            m_id, eff, max_out = "gemini-3.1-flash-lite", "low", 1500
        else:
            m_id, eff, max_out = cheapest_chat_model(), "none", 600
        return {
            "model": m_id,
            "reasoning_effort": eff,
            "max_output_tokens": max_out,
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": True,
            "context_id": context_id or "muc_luc",
            "subgoal": "đối chiếu kệ 6 ảnh bằng công cụ thị giác gemini-decision-1",
            "reason": "phát hiện lưới ảnh (role=img >= 4), bật use_visual_decision=True",
        }

    # 2. Gặp thất bại liên tiếp, lặp hành động 3+ lần, hoặc có yêu cầu nâng bậc -> nâng lên gemini-3.8-flash gỡ lỗi
    if failures >= 2 or repeats >= 3 or upgrade_requested:
        return {
            "model": "gemini-3.8-flash",
            "reasoning_effort": "medium",
            "max_output_tokens": 2200,
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": False,
            "context_id": None if failures >= 3 else context_id,
            "subgoal": "gỡ lỗi sau thất bại liên tiếp, lặp hành động hoặc yêu cầu nâng bậc",
            "reason": f"nâng bậc model mạnh (failures={failures}, repeats={repeats}, upgrade={upgrade_requested})",
        }

    # 3. Bước rủi ro cao / nhiều ràng buộc (cảnh báo lỗi, lặp 2 lần, ô OTP, nút trùng tên, hoặc quy chế khí áp)
    if (
        has_alert
        or has_aria_invalid
        or has_otp_input
        or has_dup_buttons
        or repeats >= 2
        or (context_id == "khi_ap" and has_combobox)
    ):
        return {
            "model": "gemini-3.5-flash-lite",
            "reasoning_effort": "low",
            "max_output_tokens": 1500,
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": False,
            "context_id": context_id,
            "subgoal": "xử lý bước rủi ro cao hoặc suy luận nhiều điều kiện",
            "reason": "chọn model cân bằng cho cảnh báo/OTP/nút trùng tên/quy chế/lặp",
        }

    # 4. Quầy Thu Ngân (đọc Khay ví, điền form từ verified_facts) & Buồng Khí Áp -> dùng model bậc 2 ổn định
    if context_id in ("thu_ngan", "khi_ap"):
        return {
            "model": "gemini-3.1-flash-lite",
            "reasoning_effort": "low",
            "max_output_tokens": 1500,
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": False,
            "context_id": context_id,
            "subgoal": "tuân thủ chính xác quy trình khí áp / quầy thu ngân",
            "reason": "dùng model bậc 2 ổn định cho khí áp và quầy thu ngân",
        }

    # 5. Mặc định: mở/đóng cận cảnh, đọc nhãn, xoay bánh số, form đăng nhập -> model rẻ nhất
    return {
        "model": cheapest_chat_model(),
        "reasoning_effort": "none",
        "max_output_tokens": 600,
        "temperature": 0.0,
        "send_image": False,
        "use_visual_decision": False,
        "context_id": context_id,
        "subgoal": "đọc nhãn WAI-ARIA và thực hiện thao tác cơ bản",
        "reason": "ưu tiên model chat rẻ nhất với reasoning=none cho bước đơn giản",
    }
