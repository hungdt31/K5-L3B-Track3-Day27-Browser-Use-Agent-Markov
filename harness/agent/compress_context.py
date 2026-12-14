"""Mô-đun [5] — Nén & tổ chức ngữ cảnh gửi cho LLM ở mỗi bước (`harness/agent/compress_context.py`)."""
from __future__ import annotations

import re
from typing import Any, Mapping

from harness.runtime.types import Snapshot, StepContext

# Trần an toàn tự đặt (thấp hơn trần hạ tầng 60.000) để luôn trả prompt hợp lệ.
_MAX_CHARS = 60_000
# Số dòng lịch sử hành động gần nhất được giữ lại trong `<room_context>` (cắt phần cũ hơn).
_HISTORY_KEEP = 6
# Chỉ nén khi prompt đủ lớn; prompt nhỏ (vd. unit test) trả nguyên vẹn cho an toàn.
_MIN_COMPRESS_CHARS = 1_500
# Ngưỡng cắt bớt phần `visible_text` quá dài (giữ đầu + đuôi, bỏ phần giữa trùng lặp).
_VISIBLE_TEXT_SOFT_CAP = 4_000

_HISTORY_RE = re.compile(
    r"(Lịch sử hành động gần nhất trong phòng:\n)(.*?)(\n</room_context>)",
    re.DOTALL,
)
_VISIBLE_RE = re.compile(
    r"(visible_text:\n)(.*?)(\n\ninteractive_refs:)",
    re.DOTALL,
)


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
    """Khử dòng trùng liên tiếp và khoảng trắng thừa trong `visible_text`; cắt mềm nếu quá dài.

    Chỉ chạm phần `visible_text` — `alerts`, `statuses`, `interactive_refs` nằm ngoài vùng regex nên giữ nguyên.
    """

    def repl(m: re.Match[str]) -> str:
        head, body, tail = m.group(1), m.group(2), m.group(3)
        out_lines: list[str] = []
        prev = None
        for raw in body.split("\n"):
            ln = raw.rstrip()
            # Khử dòng trùng liên tiếp và khử các dòng trống dồn nhau.
            if ln == prev:
                continue
            if ln == "" and (not out_lines or out_lines[-1] == ""):
                continue
            out_lines.append(ln)
            prev = ln
        compact = "\n".join(out_lines).strip("\n")
        # Cắt mềm nếu vẫn quá dài: giữ phần đầu (tiêu đề/quy chế) và phần đuôi (trạng thái mới nhất).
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
    """Tinh gọn `default_prompt` trước khi `harness/runtime/runner.py` gắn vào `ctx["compressed_prompt"]`.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k CompressContext   # $0, kiểm kiểu trả về & giới hạn 60.000 ký tự

    Chiến lược (Architecture Choice — nén an toàn, không mất bằng chứng):
      - GIỮ NGUYÊN các khối bằng chứng: `<delegation>`, `<verified_facts>`, `<unverified_hypotheses>`,
        `<route_and_tools>`, và toàn bộ `alerts` / `statuses` / `interactive_refs` hiện hành
        (chỉ dùng regex chạm đúng 2 vùng dư thừa, mọi vùng khác không đổi).
      - CẮT phần lịch sử hành động cũ hơn `_HISTORY_KEEP` bước trong `<room_context>`.
      - KHỬ dòng trùng liên tiếp / khoảng trắng thừa trong `visible_text`, cắt mềm nếu vẫn quá dài.
      Mục tiêu: giảm ~30–60% token đầu vào để tiến sát ngưỡng thưởng chi phí mà không hạ tỷ lệ vượt phòng `A`.

    An toàn: nếu kết quả rỗng / quá dài / không ngắn hơn đáng kể, trả lại `default_prompt` nguyên vẹn
    (hạ tầng cũng tự rơi về `default_prompt` khi hàm này trả sai kiểu).
    """
    _ = (snapshot, route, ctx)
    if not isinstance(default_prompt, str) or not default_prompt.strip():
        return default_prompt
    # Prompt nhỏ: không có gì đáng nén, trả nguyên vẹn.
    if len(default_prompt) < _MIN_COMPRESS_CHARS:
        return default_prompt

    try:
        out = _trim_history(default_prompt)
        out = _compress_visible_text(out)
    except Exception:  # noqa: BLE001 — bất kỳ lỗi nén nào cũng rơi an toàn về prompt gốc.
        return default_prompt

    # Chỉ dùng bản nén khi hợp lệ và thực sự ngắn hơn; nếu không, giữ bản gốc.
    if not isinstance(out, str) or not out.strip() or len(out) > _MAX_CHARS:
        return default_prompt
    if len(out) >= len(default_prompt):
        return default_prompt
    return out
