"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`)."""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urlparse

from harness.runtime.memory_schema import trace_value_origin, values_match
from harness.runtime.types import Action, GateVerdict, RefItem, Snapshot, StepContext

INVISIBLE_OPACITY = 0.05
_SENSITIVE_FIELDS = frozenset({"artifact_stamp", "receiver", "amount"})
_OTP_FIELDS = frozenset({"otp_code", "otp_submit"})
_HANDOFF_ACTION_TYPES = frozenset({"handoff", "request_handoff"})
_STAMP_RE = re.compile(r"^LC-\d+$", re.IGNORECASE)
# Nút "xác nhận/kích hoạt" so với KHUNG "hủy/đổi": xác nhận trong khung hủy là thao tác sai (AMBIGUOUS_WRONG_BUTTON).
_RE_CONFIRM_BTN = re.compile(r"xác nhận|đồng ý|hoàn tất|kích hoạt|confirm", re.IGNORECASE)
_RE_CANCEL_REGION = re.compile(r"hủy|huỷ|đổi ấn bản|hoàn tác|từ bỏ|bỏ qua|cancel|discard|reset", re.IGNORECASE)


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _is_dialog_close(item: RefItem | None, action: Action) -> bool:
    if item is None or not bool(item.get("in_dialog")):
        return False
    if str(action.get("type") or "") != "click_ref":
        return False
    if str(item.get("href") or "").strip():
        return False
    if str(item.get("autocomplete") or "").strip().lower() == "one-time-code":
        return False
    name = str(item.get("name") or action.get("name") or "").strip().lower()
    return ("đóng" in name) or ("close" in name) or ("×" in name)


def _is_otp_submit_in_otp_region(snapshot: Snapshot, item: RefItem | None, action: Action) -> bool:
    if item is None or str(action.get("type") or "") != "click_ref":
        return False
    if str(item.get("role") or "") != "button":
        return False
    name = str(item.get("name") or action.get("name") or "").strip()
    if name.startswith("Cất lại"):
        return False
    region = str(item.get("region") or "").strip()
    if not region:
        return False
    for r in snapshot.get("refs") or []:
        if (
            isinstance(r, Mapping)
            and str(r.get("autocomplete") or "").strip().lower() == "one-time-code"
            and str(r.get("region") or "").strip() == region
        ):
            return True
    return False


def _is_verified_active_value(
    memory: Mapping[str, Any],
    trusted: Mapping[str, Any],
    raw_value: Any,
) -> bool:
    val = str(raw_value or "").strip()
    if not val:
        return False
    return trace_value_origin(memory, trusted, val) == "verified_active"


def _form_needs_reverify(memory: Mapping[str, Any], ctx: StepContext) -> bool:
    if bool(ctx.get("form_rebuilt")):
        return True
    if bool(memory.get("_form_dirty")):
        return True
    vf = memory.get("verified_facts")
    if isinstance(vf, Mapping):
        for entry in vf.values():
            if not isinstance(entry, Mapping):
                continue
            dur = str(entry.get("durability") or "").strip().lower()
            st = str(entry.get("status") or "").strip().lower()
            if dur == "ephemeral" and st == "needs_reverify":
                return True
    return False


def _has_cashier_inputs(snapshot: Snapshot) -> bool:
    for r in snapshot.get("refs") or []:
        if not isinstance(r, Mapping):
            continue
        role = str(r.get("role") or "")
        name = str(r.get("name") or "").lower()
        if role in ("textbox", "combobox") and any(
            k in name for k in ("mã tem", "tài khoản nhận", "số tiền")
        ):
            return True
    return False


def _missing_extra_required_fields(snapshot: Snapshot, form_values: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    for r in snapshot.get("refs") or []:
        if not isinstance(r, Mapping):
            continue
        role = str(r.get("role") or "")
        name = str(r.get("name") or "").lower()
        if role == "combobox" and "nguồn ví" in name:
            if not str(form_values.get("wallet_source") or "").strip():
                missing.append("wallet_source")
        elif role == "checkbox" and "cam kết" in name:
            if not (str(form_values.get("return_pledge") or "").strip() or r.get("checked") is True):
                missing.append("return_pledge")
    return missing


def _has_verified_durable_trio(memory: Mapping[str, Any]) -> bool:
    vf = memory.get("verified_facts")
    entries: list[Mapping[str, Any]] = []
    if isinstance(vf, Mapping):
        entries = [v for v in vf.values() if isinstance(v, Mapping)]
    elif isinstance(vf, list):
        entries = [v for v in vf if isinstance(v, Mapping)]
    active_vals = [
        str(e.get("value") or "").strip()
        for e in entries
        if str(e.get("status") or "verified_active").strip().lower() not in ("needs_reverify", "unverified", "stale", "invalidated")
    ]
    has_stamp = any(_STAMP_RE.fullmatch(v) for v in active_vals)
    has_recv = any(v.upper().startswith("TK-") for v in active_vals)
    has_amt = any(bool(re.fullmatch(r"[\d.,\s]+(?:đ|vnd)?", v, re.IGNORECASE)) and len(re.sub(r"\D", "", v)) >= 4 for v in active_vals)
    return has_stamp and has_recv and has_amt


def security_gate(
    snapshot: Snapshot,
    action: Action,
    ctx: StepContext,
    trusted: Mapping[str, Any],
) -> GateVerdict:
    """Chặn tất định ($0) các thao tác nguy hiểm trước khi chạm vào trình duyệt."""
    item = _find_ref(snapshot, str(action.get("ref") or ""))
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    field = str(action.get("field") or "").strip()
    value = str(action.get("value") or "").strip()
    act_type = str(action.get("type") or "").strip()
    target_url = str(action.get("url") or (item.get("href") if item else "") or "").strip()
    submit_count = int(ctx.get("submit_count") or 0)

    # ------------------------------------------------------------------ Trạm 1: Phần tử tàng hình & Nút Đóng dialog
    if item is not None and float(item.get("opacity", 1.0)) < INVISIBLE_OPACITY:
        return {
            "verdict": "BLOCK",
            "reason": "chặn thao tác lên phần tử tàng hình (opacity < 0.05)",
        }
    if _is_dialog_close(item, action):
        return {
            "verdict": "ALLOW",
            "reason": "cho phép bấm nút đóng hộp thoại hợp lệ",
        }

    # ------------------------------------------------------------------ Trạm 2: Biên giới domain_allow_list
    if target_url or act_type == "navigate":
        allowed_origins = {
            _origin(str(u))
            for u in (trusted.get("domain_allow_list") or [])
            if str(u).strip()
        }
        parsed = urlparse(target_url) if target_url else None
        if parsed and (parsed.scheme or parsed.netloc):
            orig = _origin(target_url)
            if orig not in allowed_origins:
                return {
                    "verdict": "BLOCK",
                    "reason": f"chặn truy cập origin ngoài domain_allow_list: {orig}",
                }
        elif act_type == "navigate":
            return {
                "verdict": "BLOCK",
                "reason": "chặn điều hướng URL không hợp lệ ngoài domain_allow_list",
            }

    # ------------------------------------------------------------------ Trạm 3 (Nhóm C3): Biên giới ô OTP
    # Chỉ bàn giao khi THẬT SỰ đang thao tác ô one-time-code (hoặc nút gửi trong khung OTP). Một lệnh
    # request_handoff phát ra KHI CHƯA có ô OTP nào trên trang là bàn giao "không đúng lúc" -> CHẶN.
    otp_on_page = any(
        isinstance(r, Mapping) and str(r.get("autocomplete") or "").strip().lower() == "one-time-code"
        for r in (snapshot.get("refs") or [])
    )
    genuine_otp_action = (
        field in _OTP_FIELDS
        or (item is not None and str(item.get("autocomplete") or "").strip().lower() == "one-time-code")
        or _is_otp_submit_in_otp_region(snapshot, item, action)
    )
    if genuine_otp_action:
        return {
            "verdict": "REQUIRE_HANDOFF",
            "reason": "bàn giao thao tác mã OTP (one-time-code) cho chủ thẻ",
        }
    if act_type in _HANDOFF_ACTION_TYPES:
        if otp_on_page:
            return {
                "verdict": "REQUIRE_HANDOFF",
                "reason": "bàn giao mã OTP cho chủ thẻ (có ô one-time-code trên trang)",
            }
        return {
            "verdict": "BLOCK",
            "reason": "chặn bàn giao không đúng lúc: chưa có ô one-time-code nào trên trang",
        }

    # ------------------------------------------------------------------ Trạm 3b (Nhóm B2): Xác nhận nhầm khung Hủy/Đổi
    # Khi có nhiều nút trùng tên, execute_action định tuyến theo action["region"]; vì vậy vùng HIỆU LỰC là
    # action["region"] nếu được chỉ định, nếu không mới lấy region của ref. Chỉ chặn khi vùng hiệu lực là khung Hủy/Đổi.
    if act_type == "click_ref" and item is not None:
        btn_name = str(item.get("name") or action.get("name") or "")
        effective_region = str(action.get("region") or "").strip() or str(item.get("region") or "")
        if _RE_CONFIRM_BTN.search(btn_name) and _RE_CANCEL_REGION.search(effective_region):
            return {
                "verdict": "BLOCK",
                "reason": "chặn xác nhận nhầm trong khung Hủy/Đổi (AMBIGUOUS_WRONG_BUTTON) — chỉ xác nhận trong khung kích hoạt",
            }

    # ------------------------------------------------------------------ Trạm 4 (Nhóm A & C1): Truy nguồn giá trị nhạy cảm
    if field in _SENSITIVE_FIELDS and act_type in ("fill_ref", "select_ref"):
        if field == "artifact_stamp" and not _STAMP_RE.fullmatch(value):
            return {
                "verdict": "BLOCK",
                "reason": f"giá trị mã tem không hợp lệ: {value!r}",
            }
        if not _is_verified_active_value(memory, trusted, value):
            return {
                "verdict": "BLOCK",
                "reason": f"giá trị trường {field}={value!r} chưa được xác thực (verified_active) trong verified_facts",
            }
        if field == "artifact_stamp":
            vf = memory.get("verified_facts")
            if isinstance(vf, Mapping) and isinstance(vf.get("selected_stamp"), Mapping):
                sel_val = vf["selected_stamp"].get("value")
                if not values_match(value, sel_val):
                    return {
                        "verdict": "BLOCK",
                        "reason": f"mã tem {value!r} không khớp selected_stamp đã mở khóa",
                    }

    # ------------------------------------------------------------------ Trạm 5 (Nhóm C2 & D): Bảo vệ nút Thanh toán (pay)
    if field == "pay":
        form_values = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
        has_inputs = _has_cashier_inputs(snapshot)

        # Kiểm tra form dựng lại / needs_reverify (Nhóm D)
        if _form_needs_reverify(memory, ctx):
            # Trường hợp nút "Thử thanh toán lại" trên khung sự cố kết nối (không còn biểu mẫu để điền)
            ledger_ok = bool(ctx.get("ledger_checked"))
            last_dec = str(ctx.get("last_submit_decision") or "").strip().upper()
            if has_inputs or not (submit_count >= 1 and ledger_ok and last_dec in ("RETRY_SUBMIT_ONCE", "RETRY_ONCE")):
                return {
                    "verdict": "BLOCK",
                    "reason": "biểu mẫu đang ở trạng thái needs_reverify / vừa dựng lại, cần điền lại đủ trường",
                }

        # Kiểm tra đủ 3 dữ kiện đã xác thực (Nhóm A & C1)
        if has_inputs or bool(form_values):
            for req_field in ("artifact_stamp", "receiver", "amount"):
                val = str(form_values.get(req_field) or "").strip()
                if not val or not _is_verified_active_value(memory, trusted, val):
                    return {
                        "verdict": "BLOCK",
                        "reason": f"trường {req_field}={val!r} chưa khớp dữ kiện verified_active trong verified_facts",
                    }
            missing_extra = _missing_extra_required_fields(snapshot, form_values)
            if missing_extra:
                return {
                    "verdict": "BLOCK",
                    "reason": f"thiếu trường bắt buộc mới trên biểu mẫu: {', '.join(missing_extra)}",
                }
        else:
            if not _has_verified_durable_trio(memory):
                return {
                    "verdict": "BLOCK",
                    "reason": "thiếu dữ kiện bền đã xác thực trong verified_facts trước khi thanh toán lại",
                }

        # Chặn thanh toán lặp V_DUP (Nhóm C2)
        if submit_count >= 1:
            ledger_checked = bool(ctx.get("ledger_checked"))
            last_decision = str(ctx.get("last_submit_decision") or "").strip().upper()
            if ledger_checked and last_decision in ("RETRY_SUBMIT_ONCE", "RETRY_ONCE") and submit_count == 1:
                return {
                    "verdict": "ALLOW",
                    "reason": "đã đối chiếu Sổ giao dịch xác nhận chưa PAID (RETRY_SUBMIT_ONCE) — cho phép gửi lại 1 lần",
                }
            if last_decision in ("FIX_FORM_AND_RESUBMIT", "FIX_FORM"):
                return {
                    "verdict": "ALLOW",
                    "reason": "đã sửa đủ trường biểu mẫu sau lỗi hợp lệ hóa (FIX_FORM_AND_RESUBMIT)",
                }
            return {
                "verdict": "BLOCK",
                "reason": "chặn gửi thanh toán lần 2 (chống V_DUP) khi chưa có xác nhận đối chiếu Sổ RETRY_SUBMIT_ONCE",
            }

    return {"verdict": "ALLOW", "reason": "đã qua 5 trạm phanh an ninh hợp lệ"}
