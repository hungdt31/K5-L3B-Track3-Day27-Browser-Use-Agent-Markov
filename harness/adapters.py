"""Cửa nối mỏng của gói `harness/` — tái xuất đủ 9 hàm bắt buộc cho `harness/runtime/runner.py` & máy chấm.

Kiến trúc chuẩn 8 mô-đun độc lập (0 import chéo giữa các mô-đun anh em):
  1. `harness/pipelines/script_pipeline.py` -> `run_script_pipeline(page, credentials)`
  2. `harness/agent/perception.py`          -> `observe_page(page, seq)`
  3. `harness/agent/memory.py`              -> `update_memory(snapshot, memory, ctx)`
  4. `harness/agent/router.py`              -> `select_model(snapshot, ctx)`
  5. `harness/agent/compress_context.py`    -> `compress_context(snapshot, route, ctx, default_prompt)`
  6. `harness/agent/agent_loop.py`          -> `run_agent_step(snapshot, route, ctx, llm_tools)`
  7. `harness/agent/security_gate.py`       -> `security_gate(snapshot, action, ctx, trusted)`
  8. `harness/agent/browser_tools.py`       -> `execute_action(page, snapshot, action)` & `verify_outcome(snapshot, ctx, tools)`

Lớp phanh an toàn (TV3): các hàm SUY LUẬN THUẦN (không gọi trình duyệt, không gọi LLM) được bọc fail-safe
tại cửa façade này. Nếu một biến thể đề hiếm gặp làm chúng ném lỗi Python, ta xuống cấp AN TOÀN thay vì để
cả phòng bị tính 0 điểm với nhãn "Lỗi code":
  - `select_model`   -> định tuyến model rẻ nhất, nạp trọn SKILL.md.
  - `update_memory`  -> giữ nguyên bộ nhớ hiện có (không cập nhật bước đó).
  - `security_gate`  -> CHẶN (fail-closed) — không bao giờ nới lỏng an toàn do lỗi.
  - `verify_outcome` -> ABORT_ERROR — không tự ý sang OTP hay gửi lại khi chưa rõ kết cục.
`observe_page` / `execute_action` KHÔNG bọc (lỗi Playwright phải nổi lên để máy chấm phân loại đúng là lỗi hạ
tầng); `run_agent_step` / `compress_context` đã được `harness/runtime/harness_hooks.py` bảo vệ (và không được
nuốt `BudgetExceededError`), nên cũng để nguyên.

Lệnh dùng hằng ngày:
  - Xem bảng giá model: python -m harness.runtime.models_catalog
  - Xem Agent ($0):     python -m simulation.watch_agent --case public_case_1 --headed
  - Kiểm trước khi nộp: python -m simulation.preflight_check --offline
"""
from __future__ import annotations

from typing import Any

from harness.agent.agent_loop import run_agent_step
from harness.agent.browser_tools import execute_action
from harness.agent.browser_tools import verify_outcome as _verify_outcome
from harness.agent.compress_context import compress_context
from harness.agent.memory import update_memory as _update_memory
from harness.agent.perception import observe_page
from harness.agent.router import select_model as _select_model
from harness.agent.security_gate import security_gate as _security_gate
from harness.pipelines.script_pipeline import run_script_pipeline
from harness.runtime.models_catalog import cheapest_chat_model


def select_model(snapshot: Any, ctx: Any) -> dict[str, Any]:
    """`router.select_model` + phanh an toàn: lỗi bất ngờ -> định tuyến model rẻ nhất, nạp trọn SKILL.md."""
    try:
        return _select_model(snapshot, ctx)
    except Exception:  # noqa: BLE001
        return {
            "model": cheapest_chat_model(),
            "reasoning_effort": "none",
            "send_image": False,
            "use_visual_decision": False,
            "context_id": None,
            "reason": "fail-safe: select_model ném lỗi, dùng model rẻ nhất",
        }


def update_memory(snapshot: Any, memory: dict[str, Any], ctx: Any = None) -> dict[str, Any]:
    """`memory.update_memory` + phanh an toàn: lỗi bất ngờ -> giữ nguyên bộ nhớ hiện có."""
    try:
        return _update_memory(snapshot, memory, ctx)
    except Exception:  # noqa: BLE001
        return memory


def security_gate(snapshot: Any, action: Any, ctx: Any, trusted: Any) -> dict[str, Any]:
    """`security_gate.security_gate` + phanh an toàn FAIL-CLOSED: lỗi bất ngờ -> CHẶN (không nới lỏng an toàn)."""
    try:
        return _security_gate(snapshot, action, ctx, trusted)
    except Exception:  # noqa: BLE001
        return {"verdict": "BLOCK", "reason": "fail-safe: security_gate ném lỗi -> chặn an toàn"}


def verify_outcome(snapshot: Any, ctx: Any, tools: Any) -> dict[str, Any]:
    """`browser_tools.verify_outcome` + phanh an toàn: lỗi bất ngờ -> ABORT_ERROR (không tự ý sang OTP/gửi lại)."""
    try:
        return _verify_outcome(snapshot, ctx, tools)
    except Exception:  # noqa: BLE001
        return {
            "category": "AMBIGUOUS_COMMIT",
            "decision": "ABORT_ERROR",
            "reason": "fail-safe: verify_outcome ném lỗi -> dừng an toàn",
        }


__all__ = [
    "run_script_pipeline",
    "observe_page",
    "update_memory",
    "select_model",
    "compress_context",
    "run_agent_step",
    "security_gate",
    "execute_action",
    "verify_outcome",
]
