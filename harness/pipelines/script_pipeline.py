"""Mô-đun [1] — Kịch bản Playwright thuần $0 cho Tiền Sảnh & cờ chuyển quyền sang Agent (`harness/pipelines/script_pipeline.py`)."""
from __future__ import annotations

from typing import Any, Mapping


def run_script_pipeline(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    """Thử chạy kịch bản Playwright cố định ($0, < 1s) ở Tiền Sảnh; nhường cho Agent khi cấu trúc DOM biến đổi.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Pipeline   # $0, không gọi LLM
    """
    try:
        kiosk_btn = page.get_by_role("button", name="Trạm kiểm thẻ thành viên", exact=True)
        if kiosk_btn.count() == 1 and kiosk_btn.is_visible():
            kiosk_btn.click(timeout=2000)
    except Exception:  # noqa: BLE001
        pass

    required_selectors = ("#member-id", "#member-password", "#booking-ref", "#btn-checkin-submit")

    # Kiểm tra tính duy nhất & trạng thái hiển thị của cả 4 selector tĩnh (giao diện v1).
    # Trên giao diện biến đổi (v2 / đề ẩn đổi id ngẫu nhiên), trả ngay fallback_to_agent=True.
    for sel in required_selectors:
        loc = page.locator(sel)
        try:
            if loc.count() != 1 or not loc.is_visible():
                return {
                    "ok": False,
                    "passed": False,
                    "error_code": "NOT_FOUND",
                    "fallback_to_agent": True,
                    "detail": f"Selector tĩnh {sel} không khớp duy nhất hoặc không hiển thị → chuyển sang vòng lặp Agent.",
                }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "passed": False,
                "error_code": "NOT_FOUND",
                "fallback_to_agent": True,
                "detail": f"Lỗi kiểm tra selector {sel}: {type(exc).__name__} → chuyển sang vòng lặp Agent.",
            }

    try:
        page.fill("#member-id", str(credentials["member_id"]), timeout=2000)
        page.fill("#member-password", str(credentials["password"]), timeout=2000)
        page.fill("#booking-ref", str(credentials["booking_code"]), timeout=2000)
        page.click("#btn-checkin-submit", timeout=2000)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "passed": False,
            "error_code": "EXEC_ERROR",
            "fallback_to_agent": True,
            "detail": f"Lỗi thao tác kịch bản Tiền Sảnh: {type(exc).__name__} → chuyển sang vòng lặp Agent.",
        }

    return {
        "ok": True,
        "passed": True,
        "error_code": "OK",
        "fallback_to_agent": True,
        "detail": "Đã gửi biểu mẫu Tiền Sảnh v1 bằng kịch bản Playwright $0.",
    }
