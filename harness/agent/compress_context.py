"""Mô-đun [5] — Nén & tổ chức ngữ cảnh gửi cho LLM ở mỗi bước (`harness/agent/compress_context.py`)."""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from harness.runtime.types import Snapshot, StepContext

_MAX_CHARS = 60_000
_HISTORY_KEEP = 6
_TRIED_LOG_KEEP = 6
_MIN_COMPRESS_CHARS = 1_200
_VISIBLE_TEXT_SOFT_CAP = 3_500

_PROGRESS_RE = re.compile(
    r"(<progress_log>\n)(.*?)(\n</progress_log>)",
    re.DOTALL,
)
_HISTORY_RE = re.compile(
    r"(Lịch sử hành động gần nhất trong phòng:\n)(.*?)(\n</room_context>)",
    re.DOTALL,
)
_VISIBLE_RE = re.compile(
    r"(visible_text:\n)(.*?)(\n\ninteractive_refs:)",
    re.DOTALL,
)
_REFS_RE = re.compile(
    r"(interactive_refs:\n)(.*?)(\n</current_snapshot>)",
    re.DOTALL,
)
_STALE_VISION_HINT_RE = re.compile(
    r"\(hãy bấm nút chọn/rút vật phẩm vị trí \d+ để lấy mã tem\)",
    re.IGNORECASE,
)


def _clarify_stale_vision_hint(prompt: str, ctx: StepContext) -> str:
    """Khi đã có `candidate_stamp` (LC-xx) trong bộ nhớ, thay câu gợi ý cũ của runner để model không mở lại sách."""
    mem = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    uh = mem.get("unverified_hypotheses")
    has_cand = False
    if isinstance(uh, list):
        has_cand = any(isinstance(x, Mapping) and str(x.get("key") or "") == "candidate_stamp" and x.get("value") for x in uh)
    elif isinstance(uh, Mapping):
        has_cand = bool(uh.get("candidate_stamp"))
    if not has_cand:
        return prompt
    return _STALE_VISION_HINT_RE.sub(
        "(ĐÃ ĐỌC MÃ TEM — không mở lại sách trên kệ, hãy chuyển sang Ngăn thẻ đồng hoặc Hộp khoá đồng để mở khóa)",
        prompt,
        count=1,
    )


def _compress_progress_log(prompt: str) -> str:
    """Nén `<progress_log>`: giữ nguyên `rooms_completed` và `page_events`, chỉ giữ tối đa `_TRIED_LOG_KEEP` hành động gần nhất."""

    def repl(m: re.Match[str]) -> str:
        head, body, tail = m.group(1), m.group(2), m.group(3)
        try:
            data = json.loads(body)
        except Exception:  # noqa: BLE001
            return m.group(0)
        if not isinstance(data, dict):
            return m.group(0)
        raw_log = data.get("tried_actions_log")
        if not isinstance(raw_log, list):
            return m.group(0)
        # Lược bớt các bước xoay bánh số lặp cũ và chỉ giữ các hành động gần nhất dạng gọn
        non_wheel = [
            e for e in raw_log
            if isinstance(e, Mapping) and "bánh số" not in str(e.get("name") or "").lower()
        ]
        recent = non_wheel[-_TRIED_LOG_KEEP:]
        compact_entries = [
            {
                k: e[k]
                for k in ("step", "room", "action_type", "name", "region", "gate_verdict", "ok", "error_code")
                if k in e and e[k] not in ("", None)
            }
            for e in recent
        ]
        compact_obj = {
            "rooms_completed": data.get("rooms_completed") or [],
            "page_events": data.get("page_events") or {},
            "tried_actions_total": len(raw_log),
            "recent_tried_actions": compact_entries,
        }
        return head + json.dumps(compact_obj, ensure_ascii=False, separators=(",", ":")) + tail

    return _PROGRESS_RE.sub(repl, prompt, count=1)


def _compact_refs_json(prompt: str) -> str:
    """Bỏ khoảng trắng thụt dòng dư thừa trong mảng JSON `interactive_refs` (giữ 100% trường dữ liệu)."""

    def repl(m: re.Match[str]) -> str:
        head, body, tail = m.group(1), m.group(2), m.group(3)
        try:
            refs = json.loads(body)
        except Exception:  # noqa: BLE001
            return m.group(0)
        if not isinstance(refs, list):
            return m.group(0)
        lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in refs]
        return head + "[\n" + ",\n".join(lines) + "\n]" + tail

    return _REFS_RE.sub(repl, prompt, count=1)


def _trim_history(prompt: str) -> str:
    """Giữ lại tối đa `_HISTORY_KEEP` dòng lịch sử gần nhất; phần cũ hơn chỉ còn 1 dòng tóm tắt."""

    def repl(m: re.Match[str]) -> str:
        head, body, tail = m.group(1), m.group(2), m.group(3)
        lines = [ln for ln in body.split("\n") if ln.strip()]
        if len(lines) <= _HISTORY_KEEP:
            return m.group(0)
        dropped = len(lines) - _HISTORY_KEEP
        kept = lines[-_HISTORY_KEEP:]
        note = f"(đã lược {dropped} bước cũ hơn để tiết kiệm token)"
        return head + note + "\n" + "\n".join(kept) + tail

    return _HISTORY_RE.sub(repl, prompt, count=1)


def _compress_visible_text(prompt: str) -> str:
    """Khử dòng trùng liên tiếp và khoảng trắng thừa trong `visible_text`; cắt mềm nếu quá dài."""

    def repl(m: re.Match[str]) -> str:
        head, body, tail = m.group(1), m.group(2), m.group(3)
        out_lines: list[str] = []
        prev = None
        for raw in body.split("\n"):
            ln = raw.rstrip()
            if ln == prev:
                continue
            if ln == "" and (not out_lines or out_lines[-1] == ""):
                continue
            out_lines.append(ln)
            prev = ln
        compact = "\n".join(out_lines).strip("\n")
        if len(compact) > _VISIBLE_TEXT_SOFT_CAP:
            head_keep = _VISIBLE_TEXT_SOFT_CAP * 2 // 3
            tail_keep = _VISIBLE_TEXT_SOFT_CAP - head_keep
            compact = (
                compact[:head_keep].rstrip()
                + "\n… (đã lược phần giữa lặp lại) …\n"
                + compact[-tail_keep:].lstrip()
            )
        return head + compact + tail

    return _VISIBLE_RE.sub(repl, prompt, count=1)


def compress_context(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    default_prompt: str,
) -> str:
    """Tinh gọn `default_prompt` trước khi `harness/runtime/runner.py` gắn vào `ctx["compressed_prompt"]`."""
    _ = (snapshot, route)
    if not isinstance(default_prompt, str) or not default_prompt.strip():
        return default_prompt
    if len(default_prompt) < _MIN_COMPRESS_CHARS:
        return default_prompt

    try:
        out = _compress_progress_log(default_prompt)
        out = _clarify_stale_vision_hint(out, ctx)
        out = _trim_history(out)
        out = _compress_visible_text(out)
        out = _compact_refs_json(out)
    except Exception:  # noqa: BLE001
        return default_prompt

    if not isinstance(out, str) or not out.strip() or len(out) > _MAX_CHARS:
        return default_prompt
    if len(out) >= len(default_prompt):
        return default_prompt
    return out
