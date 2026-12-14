"""Mô-đun [2] — Quan sát DOM & Cây WAI-ARIA thuần túy (`harness/agent/perception.py`, 0 phụ thuộc `memory`)."""
from __future__ import annotations

from typing import Any

from harness.runtime.agent_dom import aria_tree, collect_raw, wait_dom_settled
from harness.runtime.types import MAX_SNAPSHOT_CHARS, RefItem, Snapshot

# Ngưỡng opacity dưới mức này được xem là phần tử tàng hình (bẫy giao diện ẩn khỏi mắt người dùng)
INVISIBLE_OPACITY = 0.05
MAX_SETTLE_ATTEMPTS = 3


def observe_page(page: Any, seq: int) -> Snapshot:
    """Thu thập `Snapshot` DOM/WAI-ARIA sạch từ trình duyệt (tách biệt hoàn toàn khỏi Working Memory).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Perception   # $0, kiểm lọc opacity & cấu trúc Snapshot
    """
    snap_id = f"s{seq}"

    # Chờ DOM ổn định (hết MutationObserver, hết aria-busy="true", hết fetch đang chờ)
    raw: dict[str, Any] = {}
    for _ in range(MAX_SETTLE_ATTEMPTS):
        wait_dom_settled(page, quiet_ms=150, timeout_ms=4000)
        raw = collect_raw(page, snap_id)
        if not raw.get("busy") and int(raw.get("pending_fetch") or 0) == 0:
            break

    refs: list[RefItem] = []
    for it in raw.get("items") or []:
        # Loại bỏ 100% phần tử tàng hình (opacity < 0.05) để mô hình không nhìn thấy nút bẫy ẩn
        try:
            opacity_val = float(it.get("opacity", 1.0))
        except (TypeError, ValueError):
            opacity_val = 1.0
        if opacity_val < INVISIBLE_OPACITY:
            continue

        refs.append({
            "ref": it["ref"],
            "role": it["role"],
            "name": it["accessible_name"],
            "region": it["region"],
            "in_dialog": it["in_dialog"],
            "tag": it["tag"],
            "input_type": it["input_type"],
            "native_id": it["native_id"],
            "autocomplete": it["autocomplete"],
            "aria_invalid": it["aria_invalid"],
            "described_by": it["described_by"],
            "options": it["options"],
            "checked": it["checked"],
            "href": it["href"],
            "src": it["src"],
            "opacity": opacity_val,
            "bbox": it["bbox"],
            "fingerprint": it["fingerprint"],
        })

    return {
        "snapshot_id": snap_id,
        "refs": refs,
        "text": str(raw.get("text") or "")[:MAX_SNAPSHOT_CHARS],
        "ax_tree": aria_tree(page),
        "alerts": list(raw.get("alerts") or []),
        "statuses": list(raw.get("statuses") or []),
        "url": str(raw.get("url") or ""),
    }
