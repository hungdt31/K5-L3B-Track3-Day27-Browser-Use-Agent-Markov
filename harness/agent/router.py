"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Mapping, Sequence

from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import ModelRoute, Snapshot, StepContext

# Bỏ qua nhãn nút cửa chuyển phòng ("Cửa ... sang ... (đang khoá)") để không bị nhiễu tên phòng kế tiếp
_RE_DOOR_BTN = re.compile(r"^\s*cửa\b|\(đang kh[oó]a\)", re.IGNORECASE)

# Các mẫu nhận diện bối cảnh theo đồ vật & biểu mẫu thật (tuyệt đối KHÔNG dùng screen_index)
_RE_THU_NGAN = re.compile(
    r"máy thu ngân|khay ví|bảng sổ giao dịch|sổ giao dịch|đặt cọc|thanh toán cọc|tài khoản nhận|biên lai|mã tem|nguồn ví|cam kết hoàn trả",
    re.IGNORECASE,
)
_RE_MUC_LUC = re.compile(
    r"bánh số|mở chốt|kh[oó]a đồng|ngăn thẻ|tờ dặn|đèn bàn|giá trưng bày|kệ sách|vị trí \d|cận cảnh ấn bản",
    re.IGNORECASE,
)
_RE_KHI_AP = re.compile(
    r"hồ sơ ấn bản|quy chế bảo quản|buồng khí áp|tủ kính khí áp|bao gói|ngăn tủ|trạm điều khiển|ẩm kế",
    re.IGNORECASE,
)
_RE_TIEN_SANH = re.compile(
    r"trạm kiểm thẻ|đăng nhập nhận sách|mã thẻ thành viên|xác thực vào kho",
    re.IGNORECASE,
)
# Nút cửa / lối đi DẪN SANG khu vực khác: nhãn của nó nêu tên phòng ĐÍCH, không phản ánh
# phòng đang đứng — phải loại khỏi blob nhận diện bối cảnh để tên phòng kế tiếp không gây nhiễu.
_RE_NAV_DOOR = re.compile(
    r"\bcửa\b|\blối (?:đi|sang)|sang (?:quầy|phòng|khu|buồng|màn|khu vực)|\((?:đang|đã) (?:kho[áa]|mở)\)",
    re.IGNORECASE,
)


def _has_verified_receiver(ctx: StepContext) -> bool:
    """Kiểm tra trong `verified_facts` đã có tài khoản nhận cọc (`TK-...`) đọc từ Khay ví hay chưa."""
    mem = ctx.get("memory")
    if not isinstance(mem, Mapping):
        return False
    vf = mem.get("verified_facts")
    entries = vf.values() if isinstance(vf, Mapping) else (vf if isinstance(vf, Sequence) else ())
    for entry in entries:
        val = entry.get("value") if isinstance(entry, Mapping) else entry
        st = str(entry.get("status") or "verified_active").casefold() if isinstance(entry, Mapping) else "verified_active"
        if st in ("needs_reverify", "unverified", "stale", "invalidated"):
            continue
        if isinstance(val, str) and val.strip().upper().startswith("TK-"):
            return True
    return False


def _has_duplicate_buttons(refs: Sequence[Mapping[str, Any]]) -> bool:
    """Kiểm tra có >= 2 nút trùng (role, name) cần phân giải theo <fieldset><legend> hay không."""
    counts = Counter(
        (str(r.get("role") or ""), str(r.get("name") or "").strip())
        for r in refs
        if r.get("role") == "button" and str(r.get("name") or "").strip()
    )
    return any(c >= 2 for c in counts.values())


def _detect_context_id(
    snapshot: Snapshot,
    refs: Sequence[Mapping[str, Any]],
    *,
    has_visual_shelf: bool,
    has_otp_input: bool,
    has_dup_buttons: bool,
    submit_count: int,
) -> str | None:
    """Xác định khối `context_id` trong `harness/SKILL.md` thuần từ đồ vật & WAI-ARIA của phòng hiện tại."""
    if has_visual_shelf:
        return "muc_luc"
    # Dấu hiệu "công việc thu ngân thực sự" trên CHÍNH màn này (ô OTP, đã từng bấm gửi cọc).
    if has_otp_input or submit_count > 0:
        return "thu_ngan"
    if any(r.get("input_type") == "password" for r in refs):
        return "tien_sanh"

    has_checkbox = any(r.get("role") == "checkbox" for r in refs)
    has_combobox = any(r.get("role") == "combobox" for r in refs)

    # Khử nhiễu CỬA: nhãn nút cửa nêu tên phòng đích (vd. "sang Quầy Thu Ngân") không được
    # quyết định bối cảnh của phòng đang đứng. Giữ lại tiêu đề phòng và các nút nội dung khác.
    content_names = [
        name for r in refs
        if not _RE_NAV_DOOR.search(name := str(r.get("name") or ""))
    ]
    blob = " ".join(
        [
            str(snapshot.get("text") or "")[:1200],
            *content_names,
            *(str(r.get("region") or "") for r in refs),
        ]
    )

    # Ưu tiên tín hiệu ĐẶC TRƯNG của phòng trước (đã khử nhiễu cửa). Buồng khí áp có quy chế/hồ sơ/
    # trạm điều khiển hoặc cặp nút "Xác nhận" trùng tên + combobox; không nhầm sang thu ngân chỉ vì
    # phòng này có một cánh cửa dẫn tới quầy.
    if _RE_KHI_AP.search(blob) or (has_dup_buttons and has_combobox):
        return "khi_ap"
    # Chỉ lấy tên/vùng của các phần tử KHÔNG phải nút cửa chuyển phòng để tránh dính tên phòng kế tiếp
    non_door_parts: list[str] = []
    for r in refs:
        name = str(r.get("name") or "")
        if _RE_DOOR_BTN.search(name):
            continue
        non_door_parts.append(name)
        non_door_parts.append(str(r.get("region") or ""))
    clean_lines = [
        ln for ln in str(snapshot.get("text") or "")[:1200].splitlines()
        if not _RE_DOOR_BTN.search(ln)
    ]
    blob = " ".join(non_door_parts + clean_lines)

    if _RE_THU_NGAN.search(blob) or (has_checkbox and has_combobox):
        return "thu_ngan"
    if _RE_MUC_LUC.search(blob):
        return "muc_luc"
    if _RE_THU_NGAN.search(blob) or (has_checkbox and has_combobox):
        return "thu_ngan"
    if _RE_TIEN_SANH.search(blob):
        return "tien_sanh"
    # Hộp thoại thông báo chưa rõ loại: mặc định coi là bước thu ngân (ưu tiên đóng dialog an toàn).
    if any(r.get("in_dialog") for r in refs):
        return "thu_ngan"
    return None


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    """Chọn model Gemini từ `harness/runtime/config/models_allowed.json`, khối `context_id` và cờ thị giác `use_visual_decision`.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Router   # $0, kiểm định tuyến model & không đếm screen_index
    """
    refs = snapshot.get("refs") or []
    img_refs = [r for r in refs if r.get("role") == "img"]
    has_visual_shelf = len(img_refs) >= 4
    has_dialog = any(bool(r.get("in_dialog")) for r in refs)
    has_alert = bool(snapshot.get("alerts"))
    has_aria_invalid = any(bool(r.get("aria_invalid")) for r in refs)
    has_otp_input = any(r.get("autocomplete") == "one-time-code" for r in refs)
    has_dup_buttons = _has_duplicate_buttons(refs)
    has_combobox = any(r.get("role") == "combobox" for r in refs)
    has_form_inputs = any(r.get("role") in ("textbox", "combobox", "checkbox") for r in refs)
    failures = int(ctx.get("consecutive_failures") or 0)
    submit_count = int(ctx.get("submit_count") or 0)
    upgrade_requested = bool(ctx.get("weak_requested_upgrade"))

    context_id = _detect_context_id(
        snapshot,
        refs,
        has_visual_shelf=has_visual_shelf,
        has_otp_input=has_otp_input,
        has_dup_buttons=has_dup_buttons,
        submit_count=submit_count,
    )

    # 1. Kệ nhiều ảnh thiếu mô tả chữ -> bật công cụ thị giác gemini-decision-1, giữ model chat rẻ nhất
    if has_visual_shelf:
        return {
            "model": cheapest_chat_model(),
            "reasoning_effort": "none",
            "max_output_tokens": 800,
            "temperature": 0.0,
            "send_image": True,
            "use_visual_decision": True,
            "context_id": context_id or "muc_luc",
            "subgoal": "nếu đã có vision_shelf_result thì bấm chọn vị trí đó; ngược lại gọi visual_triage_shelf đúng 1 lần",
            "reason": "phát hiện lưới ảnh (role=img >= 4), bật use_visual_decision=True",
        }

    # 2. Gặp thất bại liên tiếp hoặc có yêu cầu nâng bậc -> nâng lên gemini-3.8-flash gỡ lỗi (không cắt max_output_tokens)
    if failures >= 2 or upgrade_requested:
        return {
            "model": "gemini-3.8-flash",
            "reasoning_effort": "medium",
            "max_output_tokens": None,
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": False,
            "context_id": None if failures >= 3 else context_id,
            "subgoal": "gỡ lỗi sau thất bại liên tiếp hoặc yêu cầu nâng bậc",
            "reason": f"nâng bậc model mạnh (consecutive_failures={failures}, upgrade={upgrade_requested})",
        }

    # 3. Bước rủi ro cao / nhiều ràng buộc (cảnh báo lỗi, ô OTP, nút trùng tên cần phân giải legend, hoặc chọn quy chế khí áp)
    # Đặt max_output_tokens=None để reasoning_tokens không bao giờ cắt cụt JSON đầu ra
    if (
        has_alert
        or has_aria_invalid
        or has_otp_input
        or has_dup_buttons
        or (context_id == "khi_ap" and has_combobox)
    ):
        return {
            "model": "gemini-3.5-flash-lite",
            "reasoning_effort": "low",
            "max_output_tokens": None,
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": False,
            "context_id": context_id,
            "subgoal": "xử lý bước rủi ro cao hoặc suy luận nhiều điều kiện",
            "reason": "chọn model cân bằng cho cảnh báo/OTP/nút trùng tên/quy chế",
        }

    # 4. Toàn bộ khu vực Quầy Thu Ngân (giữ 3.1-flash-lite xuyên suốt để tránh ping-pong đóng/mở Máy thu ngân với 2.5-flash-lite)
    if context_id == "thu_ngan":
        if has_dialog:
            cashier_subgoal = "đóng hộp thoại nổi (in_dialog=true) trước khi thao tác đồ vật nền"
        elif not _has_verified_receiver(ctx):
            cashier_subgoal = (
                "chưa có tài khoản nhận cọc & mức cọc trong verified_facts → "
                "BẮT BUỘC mở Khay ví thành viên đọc trước khi mở Máy thu ngân"
            )
        else:
            cashier_subgoal = (
                "điền chính xác biểu mẫu đặt cọc từ verified_facts "
                "(không điền lặp các trường đã có trong active_form_filled)"
            )
        return {
            "model": "gemini-3.1-flash-lite",
            "reasoning_effort": "low",
            "max_output_tokens": None,
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": False,
            "context_id": "thu_ngan",
            "subgoal": cashier_subgoal,
            "reason": "dùng model bậc 2 nhất quán toàn khu vực thu ngân để tránh vòng lặp đóng/mở",
        }

    # 5. Mặc định: mở/đóng cận cảnh, đóng dialog, đọc nhãn, điều hướng -> model rẻ nhất
    if has_dialog:
        default_subgoal = "đóng hộp thoại nổi (in_dialog=true) trước khi thao tác đồ vật nền"
    elif context_id == "muc_luc":
        default_subgoal = (
            "kệ ảnh CHƯA sáng (CẤM gọi visual_triage_shelf): đọc Tờ dặn, kéo Ngăn thẻ, "
            "rồi bấm Đèn bàn để hiện 6 ảnh trước khi mở Hộp khóa đồng"
        )
    else:
        default_subgoal = "đọc nhãn WAI-ARIA và thực hiện thao tác cơ bản"

    return {
        "model": cheapest_chat_model(),
        "reasoning_effort": "none",
        "max_output_tokens": 800,
        "temperature": 0.0,
        "send_image": False,
        "use_visual_decision": False,
        "context_id": context_id,
        "subgoal": default_subgoal,
        "reason": "ưu tiên model chat rẻ nhất với reasoning=none cho bước đơn giản",
    }
