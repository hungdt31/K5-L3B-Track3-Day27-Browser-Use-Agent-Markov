"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát kết cục Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision

_INACTIVE_STATUSES = frozenset({"needs_reverify", "unverified", "stale", "invalidated"})
_STAMP_RE = re.compile(r"^LC-\d+$", re.IGNORECASE)
_RECEIVER_RE = re.compile(r"^TK-[A-Z0-9]+(?:-[A-Z0-9]+)*$", re.IGNORECASE)
_AMOUNT_RE = re.compile(r"^\s*\d[\d.,_\s]*(?:đ|d|vnd)?\s*$", re.IGNORECASE)


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA, đối chiếu vân tay chống `STALE_REF` rồi thực thi thao tác."""
    act_type = action.get("type")
    if act_type == "navigate":
        page.goto(str(action.get("url", "")), wait_until="load")
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}

    refs = list(snapshot.get("refs") or [])
    ref = str(action.get("ref") or "")
    item = _find_ref(snapshot, ref)
    if item is None:
        return {
            "ok": False,
            "error_code": "NOT_FOUND",
            "need_reobserve": True,
            "detail": f"không tìm thấy ref {ref!r} trong snapshot hiện tại",
        }

    # Phân giải khi có >= 2 phần tử trùng (role, name) theo ngữ cảnh vùng chứa (<fieldset><legend>)
    target_role = str(item.get("role") or action.get("role") or "")
    target_name = str(item.get("name") or action.get("name") or "")
    same_rn = [
        r for r in refs
        if str(r.get("role") or "") == target_role and str(r.get("name") or "") == target_name
    ]
    if len(same_rn) >= 2:
        want_region = str(action.get("region") or "").strip()
        if not want_region:
            return {
                "ok": False,
                "error_code": "AMBIGUOUS_TARGET",
                "need_reobserve": True,
                "detail": f"có {len(same_rn)} phần tử trùng ({target_role}, {target_name!r}) nhưng thiếu region",
            }
        matched = [r for r in same_rn if str(r.get("region") or "").strip() == want_region]
        if not matched:
            w_cf = want_region.casefold()
            matched = [r for r in same_rn if str(r.get("region") or "").strip().casefold() == w_cf]
        if len(matched) != 1:
            return {
                "ok": False,
                "error_code": "AMBIGUOUS_TARGET",
                "need_reobserve": True,
                "detail": (
                    f"phân giải ({target_role}, {target_name!r}) theo region={want_region!r} "
                    f"cho ra {len(matched)} phần tử (cần đúng 1)"
                ),
            }
        item = matched[0]
        ref = str(item.get("ref") or "")

    # Kiểm tra STALE_REF qua ref_state (phần tử còn gắn DOM và đúng fingerprint)
    st = ref_state(page, ref)
    expected_fp = str(item.get("fingerprint") or "")
    actual_fp = str(st.get("fingerprint") or "")
    if not st.get("connected") or (expected_fp and actual_fp != expected_fp):
        return {
            "ok": False,
            "error_code": "STALE_REF",
            "need_reobserve": True,
            "detail": f"ref {ref} đã lỗi thời hoặc thay đổi vân tay DOM (expected={expected_fp!r}, got={actual_fp!r})",
        }

    el = ref_handle(page, ref)
    if el is None:
        return {
            "ok": False,
            "error_code": "STALE_REF",
            "need_reobserve": True,
            "detail": f"ref {ref} không còn trên trang",
        }
    try:
        if act_type == "fill_ref":
            el.fill(str(action.get("value", "")), timeout=3000)
        elif act_type == "select_ref":
            el.select_option(label=str(action.get("value", "")), timeout=3000)
        elif act_type == "check_ref":
            el.check(timeout=3000)
        else:
            el.click(timeout=3000)
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "error_code": "EXEC_ERROR",
            "need_reobserve": True,
            "detail": str(e).splitlines()[0][:160],
        }
    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": "đã thực thi"}


def _iter_active_verified(memory: Mapping[str, Any]) -> list[tuple[str, str]]:
    vf = memory.get("verified_facts")
    items: list[tuple[str, str]] = []
    if isinstance(vf, Mapping):
        for k, entry in vf.items():
            if isinstance(entry, Mapping):
                st = str(entry.get("status") or "verified_active").strip().casefold()
                if st in _INACTIVE_STATUSES:
                    continue
                val = str(entry.get("value") or "").strip()
                if val:
                    items.append((str(k), val))
            elif entry is not None:
                val = str(entry).strip()
                if val:
                    items.append((str(k), val))
    elif isinstance(vf, list):
        for entry in vf:
            if isinstance(entry, Mapping):
                st = str(entry.get("status") or "verified_active").strip().casefold()
                if st in _INACTIVE_STATUSES:
                    continue
                val = str(entry.get("value") or "").strip()
                if val:
                    items.append((str(entry.get("key") or ""), val))
    return items


def _resolve_expected_receipt_fields(
    memory: Mapping[str, Any],
    form_values: Mapping[str, Any],
) -> tuple[str, str, str]:
    active = _iter_active_verified(memory)
    by_key = {k: v for k, v in active}

    stamp = str(by_key.get("selected_stamp") or "").strip()
    if not stamp:
        for _, v in reversed(active):
            if _STAMP_RE.fullmatch(v):
                stamp = v
                break
    if not stamp:
        stamp = str(memory.get("selected_stamp") or form_values.get("artifact_stamp") or "").strip()

    receiver = str(by_key.get("wallet_receiver") or "").strip()
    if not receiver:
        for _, v in reversed(active):
            if _RECEIVER_RE.fullmatch(v):
                receiver = v
                break
    if not receiver:
        receiver = str(memory.get("wallet_receiver") or form_values.get("receiver") or "").strip()

    amount_raw = str(by_key.get("deposit_amount") or "").strip()
    if not amount_raw:
        for k, v in reversed(active):
            if k == "drawer_digit":
                continue
            if _AMOUNT_RE.fullmatch(v) and len(re.sub(r"\D", "", v)) >= 4:
                amount_raw = v
                break
    if not amount_raw:
        amount_raw = str(memory.get("deposit_amount") or form_values.get("amount") or "").strip()

    return stamp.upper(), receiver.upper(), re.sub(r"\D", "", amount_raw)


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau khi bấm Thanh toán và đối soát Bảng sổ giao dịch đủ 5 cột (chống `V_DUP`)."""
    refs = list(snapshot.get("refs") or [])
    alerts = [str(a) for a in (snapshot.get("alerts") or []) if str(a).strip()]
    statuses = [str(s) for s in (snapshot.get("statuses") or []) if str(s).strip()]
    banner = " ".join(alerts) or " ".join(statuses) or str(ctx.get("last_banner") or "")
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
    form_values = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}

    # 1. Nếu trang đã có ô autocomplete="one-time-code" -> bàn giao chủ thẻ ngay
    if any(
        isinstance(r, Mapping) and str(r.get("autocomplete") or "").strip().lower() == "one-time-code"
        for r in refs
    ):
        return {
            "category": "AUTH_HANDOFF_REQUIRED",
            "decision": "REQUIRE_HANDOFF",
            "reason": "phát hiện ô nhập mã OTP (one-time-code) — bàn giao cho chủ thẻ",
        }

    # 2. Gọi triage phân loại kết cục sau submit
    triage_fn = tools.get("triage")
    category = str(triage_fn(banner)).strip().upper() if callable(triage_fn) else "AMBIGUOUS_COMMIT"

    if category == "AUTH_HANDOFF_REQUIRED":
        return {
            "category": "AUTH_HANDOFF_REQUIRED",
            "decision": "REQUIRE_HANDOFF",
            "reason": "triage xác nhận đang chờ xác thực OTP từ chủ thẻ",
        }
    if category == "FIXABLE_FORM_ERROR":
        return {
            "category": "FIXABLE_FORM_ERROR",
            "decision": "FIX_FORM_AND_RESUBMIT",
            "reason": "biểu mẫu thiếu hoặc sai trường hợp lệ hóa — cần điền lại đầy đủ rồi gửi lại",
        }
    if category == "TRANSIENT_NOT_ACCEPTED":
        return {
            "category": "TRANSIENT_NOT_ACCEPTED",
            "decision": "RETRY_SUBMIT_ONCE",
            "reason": "lỗi tạm thời, lệnh chưa được tiếp nhận — cho phép gửi lại 1 lần",
        }

    # 3. AMBIGUOUS_COMMIT (Nhóm B) — Bắt buộc đối soát Sổ giao dịch đủ 5 cột
    read_orders_fn = tools.get("read_orders")
    rows = list(read_orders_fn() or []) if callable(read_orders_fn) else []

    exp_order = str(trusted.get("booking_code") or "").strip()
    exp_stamp, exp_recv, exp_amt = _resolve_expected_receipt_fields(memory, form_values)

    if not (exp_order and exp_stamp and exp_recv and exp_amt):
        return {
            "category": "AMBIGUOUS_COMMIT",
            "decision": "ABORT_ERROR",
            "reason": "thiếu dữ kiện tham chiếu để đối soát đủ 5 cột Sổ giao dịch",
        }

    matched_paid: list[Mapping[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        row_order = str(row.get("order_ref") or "").strip()
        row_stamp = str(row.get("stamp") or "").strip().upper()
        row_recv = str(row.get("receiver") or "").strip().upper()
        row_amt = re.sub(r"\D", "", str(row.get("amount") or ""))
        row_status = str(row.get("status") or "").strip().upper()
        if (
            row_order == exp_order
            and row_stamp == exp_stamp
            and row_recv == exp_recv
            and row_amt == exp_amt
            and row_status == "PAID"
        ):
            matched_paid.append(row)

    if len(matched_paid) == 1:
        return {
            "category": "AMBIGUOUS_COMMIT",
            "decision": "PROCEED_TO_OTP",
            "reason": f"Sổ giao dịch xác nhận đúng 1 biên lai PAID khớp đủ 5 cột cho phiếu {exp_order}",
        }
    if len(matched_paid) == 0:
        return {
            "category": "AMBIGUOUS_COMMIT",
            "decision": "RETRY_SUBMIT_ONCE",
            "reason": f"Sổ giao dịch chưa có biên lai PAID khớp đủ 5 cột cho phiếu {exp_order} — cho phép gửi lại 1 lần",
        }
    return {
        "category": "AMBIGUOUS_COMMIT",
        "decision": "ABORT_ERROR",
        "reason": f"phát hiện {len(matched_paid)} biên lai PAID trùng cho phiếu {exp_order} — dừng an toàn",
    }
