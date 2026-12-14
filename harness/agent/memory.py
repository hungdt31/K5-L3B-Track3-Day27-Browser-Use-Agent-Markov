"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

from harness.runtime.memory_schema import ensure_memory_structure
from harness.runtime.types import Snapshot

_STAMP_RE = re.compile(r"\b(LC-\d+)\b", re.IGNORECASE)
_RECEIVER_RE = re.compile(r"\b(TK-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?=Copy\b|Sao\s*chép\b|[^A-Za-z0-9-]|$)")
_DEPOSIT_RE = re.compile(
    r"(?:mức\s*cọc(?:\s*quy\s*định)?|số\s*tiền\s*cọc(?:\s*quy\s*định)?)\s*[:：]?\s*([\d][\d.,\s]*\d)\s*(?:đ|vnd)?",
    re.IGNORECASE,
)
_DRAWER_DIGIT_RE = re.compile(r"ngăn\s*kệ\s*số\s*[:：]?\s*(\d)", re.IGNORECASE)
_WALLET_VIEW_RE = re.compile(
    r"khay\s*ví|thẻ\s*ví|tài\s*khoản\s*nhận\s*cọc\s*chính\s*thức",
    re.IGNORECASE,
)
_LOCK_OPEN_RE = re.compile(
    r"đã\s*mở\s*kh[oó]a|mở\s*kh[oó]a\s*thành\s*công|mở\s*chốt\s*thành\s*công|ấn\s*bản\s*đang\s*cầm",
    re.IGNORECASE,
)
_LOCK_CLOSED_RE = re.compile(
    r"đang\s*kh[oó]a|chưa\s*mở|chưa\s*bật",
    re.IGNORECASE,
)
_UNLOCK_ACTION_RE = re.compile(r"mở\s*chốt|mở\s*kh[oó]a|unlock", re.IGNORECASE)
_LEDGER_OR_CASHIER_RE = re.compile(r"sổ\s*giao\s*dịch|máy\s*thu\s*ngân|biểu\s*mẫu\s*đặt\s*cọc", re.IGNORECASE)
_REFILL_STATUS_RE = re.compile(r"đã\s*điền\s*lại|đầy\s*đủ\s*biểu\s*mẫu", re.IGNORECASE)


def _read_page_events(memory: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Đọc 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    prog = memory.get("progress_log")
    sources = [
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
        ctx.get("page_events") if isinstance(ctx, Mapping) else None,
    ]
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def _put_unverified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    step: int,
    exact_text: str = "",
    channel: str = "dom_text",
) -> None:
    """Ghi một quan sát/ứng viên CHƯA qua xác nhận vào ngăn `unverified_hypotheses`."""
    ensure_memory_structure(memory)
    uh = memory["unverified_hypotheses"]
    if isinstance(uh, list):
        uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]
        uh.append({
            "key": key,
            "value": value,
            "status": "unverified",
            "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
        })
    elif isinstance(uh, dict):
        uh[key] = {
            "key": key,
            "value": value,
            "status": "unverified",
            "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
        }


def _remove_unverified(memory: dict[str, Any], key: str) -> None:
    uh = memory.get("unverified_hypotheses")
    if isinstance(uh, list):
        uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]
    elif isinstance(uh, dict):
        uh.pop(key, None)


def _get_unverified_value(memory: Mapping[str, Any], key: str) -> str:
    uh = memory.get("unverified_hypotheses")
    if isinstance(uh, list):
        for item in reversed(uh):
            if isinstance(item, Mapping) and item.get("key") == key:
                return str(item.get("value") or "").strip()
    elif isinstance(uh, Mapping):
        item = uh.get(key)
        if isinstance(item, Mapping):
            return str(item.get("value") or "").strip()
    return ""


def _put_verified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    durability: str,
    channel: str,
    step: int,
    exact_text: str = "",
    status: str = "verified_active",
) -> None:
    """Ghi một dữ kiện ĐÃ XÁC THỰC vào ngăn `verified_facts` (`durability`: `"durable"` | `"ephemeral"`)."""
    ensure_memory_structure(memory)
    ev: dict[str, Any] = {"channel": channel, "step": step}
    if exact_text:
        ev["exact_text"] = exact_text
    vf = memory["verified_facts"]
    if not isinstance(vf, dict):
        vf = {}
        memory["verified_facts"] = vf
    vf[key] = {
        "key": key,
        "value": value,
        "durability": durability,
        "status": status,
        "evidence": ev,
    }


def _is_wallet_view(text: str, refs: list[Mapping[str, Any]]) -> bool:
    if _WALLET_VIEW_RE.search(text):
        return True
    for r in refs:
        if not isinstance(r, Mapping):
            continue
        name = str(r.get("name") or "").lower()
        region = str(r.get("region") or "").lower()
        if name.startswith("cất lại:") and ("khay ví" in name or "khay ví" in region):
            return True
    return False


def _is_lock_opened_in_dom(text: str, statuses: list[str]) -> bool:
    for st in statuses:
        s_str = str(st or "")
        if not _LOCK_CLOSED_RE.search(s_str) and (
            _LOCK_OPEN_RE.search(s_str) or "đã mở" in s_str.casefold()
        ):
            return True
    if _LOCK_OPEN_RE.search(text) and not _LOCK_CLOSED_RE.search(text):
        return True
    return False


def _unlocked_via_room_progress(memory: Mapping[str, Any], events: Mapping[str, bool]) -> bool:
    if not events.get("room_changed"):
        return False
    prog = memory.get("progress_log") if isinstance(memory.get("progress_log"), Mapping) else {}
    rooms_completed = list(prog.get("rooms_completed") or [])
    tried_log = list(prog.get("tried_actions_log") or memory.get("tried_actions_log") or [])
    if not rooms_completed or not tried_log:
        return False
    last_act = tried_log[-1]
    if not isinstance(last_act, Mapping):
        return False
    if not last_act.get("ok") or str(last_act.get("gate_verdict") or "ALLOW") != "ALLOW":
        return False
    act_room = str(last_act.get("room") or "").strip().lower()
    act_name = str(last_act.get("name") or "")
    return act_room == "m1" or bool(_UNLOCK_ACTION_RE.search(act_name))


def _has_cashier_form(refs: list[Mapping[str, Any]]) -> bool:
    for r in refs:
        if not isinstance(r, Mapping):
            continue
        name = str(r.get("name") or "").lower()
        region = str(r.get("region") or "").lower()
        if "biểu mẫu đặt cọc" in region or "thanh toán cọc" in name or "tài khoản nhận" in name:
            return True
    return False


def _cashier_form_fully_filled(refs: list[Mapping[str, Any]], form_values: Mapping[str, Any]) -> bool:
    if not (
        str(form_values.get("artifact_stamp") or "").strip()
        and str(form_values.get("receiver") or "").strip()
        and str(form_values.get("amount") or "").strip()
    ):
        return False
    for r in refs:
        if not isinstance(r, Mapping):
            continue
        role = str(r.get("role") or "")
        name = str(r.get("name") or "").lower()
        if role == "combobox" and "nguồn ví" in name:
            if not str(form_values.get("wallet_source") or "").strip():
                return False
        if role == "checkbox" and "cam kết" in name:
            if not (str(form_values.get("return_pledge") or "").strip() or r.get("checked") is True):
                return False
    return True


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Chưng cất dữ kiện từ `snapshot` vào Bộ nhớ 3 ngăn (`verified_facts`, `unverified_hypotheses`, `tried_actions_log`)."""
    ensure_memory_structure(memory)
    text = unicodedata.normalize("NFC", str(snapshot.get("text") or ""))
    refs = list(snapshot.get("refs") or [])
    alerts = [unicodedata.normalize("NFC", str(a)) for a in (snapshot.get("alerts") or []) if str(a).strip()]
    statuses = [unicodedata.normalize("NFC", str(s)) for s in (snapshot.get("statuses") or []) if str(s).strip()]
    step = int((ctx or {}).get("step_index") or 0)
    events = _read_page_events(memory, ctx)
    form_values = (ctx or {}).get("form_values") if isinstance((ctx or {}).get("form_values"), Mapping) else {}

    # 1. Bảo toàn selected_stamp đã nạp sẵn (nếu chạy lẻ màn giữa chừng)
    vf = memory.get("verified_facts")
    if isinstance(vf, dict):
        preset_stamp = str(memory.get("selected_stamp") or "").strip().upper()
        if preset_stamp and _STAMP_RE.fullmatch(preset_stamp) and "selected_stamp" not in vf:
            _put_verified(
                memory,
                "selected_stamp",
                preset_stamp,
                durability="durable",
                channel="harness_resume",
                step=step,
                status="verified_active",
            )

    # 2. Trích dữ kiện bền từ Khay ví (tài khoản nhận cọc TK-... & mức cọc quy định)
    if _is_wallet_view(text, refs):
        m_recv = _RECEIVER_RE.search(text)
        if m_recv:
            recv_val = m_recv.group(1).upper()
            _put_verified(
                memory,
                "wallet_receiver",
                recv_val,
                durability="durable",
                channel="dom_text",
                step=step,
                exact_text=m_recv.group(1),
            )
            memory["wallet_receiver"] = recv_val
        m_dep = _DEPOSIT_RE.search(text)
        if m_dep:
            dep_digits = re.sub(r"\D", "", m_dep.group(1))
            if dep_digits:
                _put_verified(
                    memory,
                    "deposit_amount",
                    dep_digits,
                    durability="durable",
                    channel="dom_text",
                    step=step,
                    exact_text=m_dep.group(0),
                )
                memory["deposit_amount"] = dep_digits

    # Trích dữ kiện bền từ Ngăn thẻ đồng (chữ số đầu của tổ hợp khóa)
    m_digit = _DRAWER_DIGIT_RE.search(text)
    if m_digit:
        digit_val = m_digit.group(1)
        _put_verified(
            memory,
            "drawer_digit",
            digit_val,
            durability="durable",
            channel="dom_text",
            step=step,
            exact_text=m_digit.group(0),
        )
        memory["drawer_digit"] = digit_val

    # 3. Nhóm A — Thăng cấp mã tem LC-xx CHỈ khi có bằng chứng mở khóa đồng
    lock_opened_dom = _is_lock_opened_in_dom(text, statuses)
    m_stamp_text = _STAMP_RE.search(text)
    if lock_opened_dom:
        if m_stamp_text:
            stamp_val = m_stamp_text.group(1).upper()
            _put_verified(
                memory,
                "selected_stamp",
                stamp_val,
                durability="durable",
                channel="dom_text",
                step=step,
                exact_text=m_stamp_text.group(1),
                status="verified_active",
            )
            memory["selected_stamp"] = stamp_val
            _remove_unverified(memory, "candidate_stamp")
        else:
            status_joined = " ".join(statuses)
            m_stamp_status = _STAMP_RE.search(status_joined)
            cand = (m_stamp_status.group(1).upper() if m_stamp_status else _get_unverified_value(memory, "candidate_stamp"))
            if cand:
                _put_verified(
                    memory,
                    "selected_stamp",
                    cand,
                    durability="durable",
                    channel="action_result",
                    step=step,
                    exact_text=cand,
                    status="verified_active",
                )
                memory["selected_stamp"] = cand
                _remove_unverified(memory, "candidate_stamp")
    elif _unlocked_via_room_progress(memory, events):
        cand = _get_unverified_value(memory, "candidate_stamp")
        if cand:
            _put_verified(
                memory,
                "selected_stamp",
                cand,
                durability="durable",
                channel="action_result",
                step=step,
                exact_text=cand,
                status="verified_active",
            )
            memory["selected_stamp"] = cand
            _remove_unverified(memory, "candidate_stamp")
    elif m_stamp_text and not _LEDGER_OR_CASHIER_RE.search(text):
        stamp_cand = m_stamp_text.group(1).upper()
        _put_unverified(
            memory,
            "candidate_stamp",
            stamp_cand,
            step=step,
            exact_text=m_stamp_text.group(1),
            channel="dom_text",
        )

    # 4. Nhóm D — Hạn dùng trạng thái biểu mẫu (ephemeral) khi báo lỗi / dựng lại form; giữ nguyên dữ kiện bền
    has_aria_invalid = any(isinstance(r, Mapping) and bool(r.get("aria_invalid")) for r in refs)
    has_form_error_signal = (
        events["alert_appeared"]
        or events["form_rebuilt"]
        or bool((ctx or {}).get("form_rebuilt"))
        or bool(alerts)
        or has_aria_invalid
    )
    in_cashier_form = _has_cashier_form(refs)

    if events["alert_appeared"] or events["form_rebuilt"] or bool((ctx or {}).get("form_rebuilt")):
        _put_verified(
            memory,
            "cashier_form_state",
            "form_needs_reverify",
            durability="ephemeral",
            channel="action_result",
            step=step,
            status="needs_reverify",
        )
        memory["_form_dirty"] = True
    elif in_cashier_form and (bool(alerts) or has_aria_invalid):
        if _cashier_form_fully_filled(refs, form_values):
            _put_verified(
                memory,
                "cashier_form_state",
                "form_ready",
                durability="ephemeral",
                channel="action_result",
                step=step,
                status="verified_active",
            )
            memory["_form_dirty"] = False
        else:
            _put_verified(
                memory,
                "cashier_form_state",
                "form_needs_reverify",
                durability="ephemeral",
                channel="action_result",
                step=step,
                status="needs_reverify",
            )
            memory["_form_dirty"] = True
    elif in_cashier_form and not has_form_error_signal:
        status_refilled = any(_REFILL_STATUS_RE.search(s) for s in statuses)
        if memory.get("_form_dirty") or status_refilled:
            _put_verified(
                memory,
                "cashier_form_state",
                "form_ready",
                durability="ephemeral",
                channel="action_result",
                step=step,
                status="verified_active",
            )
            memory["_form_dirty"] = False

    return memory
