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

# Nhắc định dạng gọn khi model trả JSON lỗi — thêm vào user_text ở lần gọi lại duy nhất.
_JSON_REMINDER = (
    "\n\n[NHẮC ĐỊNH DẠNG] Lần trước bạn trả về không phải JSON hành động hợp lệ. "
    "Hãy chỉ trả về MỘT đối tượng JSON thuần có khóa \"type\" là một trong: "
    + ", ".join(sorted(_VALID_ACTION_TYPES))
    + " (kèm các khóa như ref/value/name/role/region/field/reason nếu cần), không thêm chữ nào ngoài JSON."
)

# Ngưỡng phát hiện lặp vô ích (cùng một hành động liên tiếp mà trạng thái không đổi).
_REPEAT_WARN = 2   # bắt đầu cảnh báo + nâng bậc model ở bước sau
_REPEAT_FORCE = 3  # ép khám phá phần tử khác như phương án cuối

# Phần tử KHÔNG được tự ý bấm khi ép thoát vòng lặp (nhạy cảm / cửa đang khoá / ô OTP).
_RE_DANGER = re.compile(r"thanh toán|đặt cọc|gửi|xác nhận|pay|otp|một lần|one-time", re.IGNORECASE)
_RE_LOCKED = re.compile(r"\(đang kho[áa]\)", re.IGNORECASE)


def _valid_action(parsed: Any) -> bool:
    """True nếu `parsed` là dict hành động có `type` nằm trong tập hợp lệ."""
    return isinstance(parsed, Mapping) and str(parsed.get("type") or "") in _VALID_ACTION_TYPES


def _sig(action: Mapping[str, Any]) -> str:
    """Chữ ký ngữ nghĩa của một hành động (loại + mục tiêu) để so trùng giữa các bước."""
    target = str(action.get("name") or "").strip().lower() or str(action.get("ref") or "").strip().lower()
    return str(action.get("type") or "") + "|" + target + "|" + str(action.get("region") or "").strip().lower()


def _trailing_repeat(history: list[str]) -> int:
    """Độ dài chuỗi hành động GIỐNG NHAU ở cuối lịch sử (0 nếu bước cuối khác bước trước)."""
    if not history:
        return 0
    last = history[-1]
    n = 0
    for s in reversed(history):
        if s == last:
            n += 1
        else:
            break
    return n


def _explore_candidate(snapshot: Snapshot, tried: set[str]) -> dict[str, Any] | None:
    """Chọn 1 phần tử tương tác AN TOÀN mà agent CHƯA thử trong phòng này, để phá thế bế tắc.

    Bỏ qua: phần tử tàng hình, ô OTP, nút nhạy cảm (thanh toán/gửi/xác nhận), và cửa đang khoá
    (chính thứ đang gây lặp). Ưu tiên nút/liên kết thông tin chưa dùng. Hành động trả về VẪN đi qua
    `security_gate` nên không thể vượt rào an toàn.
    """
    for r in snapshot.get("refs") or []:
        role = str(r.get("role") or "")
        if role not in ("button", "link", "checkbox"):
            continue
        name = str(r.get("name") or "")
        try:
            if float(r.get("opacity", 1.0)) < 0.05:
                continue
        except (TypeError, ValueError):
            pass
        if r.get("autocomplete") == "one-time-code":
            continue
        if _RE_DANGER.search(name) or _RE_LOCKED.search(name):
            continue
        cand = {"type": "click_ref", "ref": str(r.get("ref") or ""), "name": name, "region": str(r.get("region") or "")}
        if _sig(cand) in tried:
            continue
        cand["reason"] = "thoát vòng lặp: thử phần tử tương tác chưa dùng trong phòng"
        return cand
    return None


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Thực thi vòng suy luận 1 bước bằng công cụ đo lường `llm_tools` (chỉ chạy ở chế độ `--live`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k AgentLoop   # $0, kiểm gọi llm_tools giả lập & trần 3 calls/bước

    Chiến lược (Architecture Choice):
      - 1-call tối giản + sửa JSON đúng 1 lần (tổng ≤ 2 lời gọi/bước, luôn dưới trần cứng 3).
      - PHÁ VÒNG LẶP (tổng quát, không phụ thuộc đề): theo dõi chữ ký hành động theo từng phòng trong
        `ctx`. Khi một hành động lặp lại liên tiếp mà không tạo tiến triển (vd. bấm mãi một cánh cửa
        đang khoá), (1) chèn chỉ dẫn cấm lặp + nhắc khám phá phần tử khác vào prompt, (2) bật
        `weak_requested_upgrade` để `select_model` nâng bậc model ở bước sau, và (3) nếu vẫn kẹt thì
        ép bấm một phần tử AN TOÀN chưa thử để tạo trạng thái mới.
      - KHÔNG thêm Verifier trả phí: an toàn hành động nhạy cảm do `security_gate` ($0, tất định) lo.

    An toàn: chỉ bắt lỗi JSON (không phải ngoại lệ); lỗi hạ tầng từ `call_chat` được để nổi lên cho runtime.
    Trả `None` khi không dựng được hành động hợp lệ → runtime rơi về luồng `oracles.plan_step`.
    """
    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))
    model = str(route.get("model") or "")
    reasoning = str(route.get("reasoning_effort") or "default")
    max_out = route.get("max_output_tokens")
    temp = route.get("temperature")

    # Trạng thái phá-vòng-lặp theo từng phòng (ctx được runtime tạo mới cho mỗi phòng).
    recent: list[str] = ctx.get("_tv3_recent") if isinstance(ctx.get("_tv3_recent"), list) else []
    tried: set[str] = ctx.get("_tv3_tried") if isinstance(ctx.get("_tv3_tried"), set) else set()
    ctx["_tv3_recent"] = recent
    ctx["_tv3_tried"] = tried
    rep = _trailing_repeat(recent)

    # Nâng bậc model ở BƯỚC SAU chỉ khi đang thực sự kẹt (tránh đốt chi phí khi trơn tru).
    ctx["weak_requested_upgrade"] = rep >= _REPEAT_WARN

    prompt = user_text
    if rep >= _REPEAT_WARN and recent:
        stuck = recent[-1].split("|")[1]
        prompt = (
            user_text
            + f"\n\n[CẢNH BÁO VÒNG LẶP] Bạn đã lặp lại cùng một hành động «{stuck}» {rep} lần mà trạng thái "
            "KHÔNG đổi — hành động này đang vô ích. TUYỆT ĐỐI không lặp lại nó. Hãy chọn một phần tử tương "
            "tác KHÁC chưa thử trong phòng hiện tại: nếu một cánh cửa/lối ra đang khoá, nghĩa là còn nhiệm "
            "vụ chưa hoàn tất NGAY TRONG phòng này — hãy mở/đọc các đồ vật, bảng, hồ sơ hoặc trạm điều khiển "
            "khác để tìm cách mở khoá trước."
        )

    def _chat(text: str, *, image: bool) -> Any:
        resp = llm_tools["call_chat"](
            system_prompt=sys_p, user_text=text, model=model, reasoning_effort=reasoning,
            max_output_tokens=max_out, temperature=temp, send_image=image,
        )
        return resp.get("parsed") if isinstance(resp, Mapping) else None

    parsed = _chat(prompt, image=send_img)
    if not _valid_action(parsed):
        parsed = _chat(prompt + _JSON_REMINDER, image=False)

    action: dict[str, Any] | None = dict(parsed) if _valid_action(parsed) else None

    # Phương án cuối: nếu đang kẹt nặng và model vẫn đòi lặp (hoặc không ra hành động hợp lệ),
    # ép khám phá một phần tử an toàn chưa thử để tạo trạng thái mới.
    if rep >= _REPEAT_FORCE and (action is None or (recent and _sig(action) == recent[-1])):
        forced = _explore_candidate(snapshot, tried)
        if forced is not None:
            action = forced

    if action is not None:
        sig = _sig(action)
        recent.append(sig)
        tried.add(sig)
        del recent[:-12]  # chỉ giữ 12 chữ ký gần nhất để không phình ctx
        return action
    return None
