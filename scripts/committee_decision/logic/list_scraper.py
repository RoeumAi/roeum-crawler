"""산재보험재심사·고용보험심사 결정 목록 — 실제 일은 scripts/core/lawgokr_committee.py 가 한다."""
import asyncio

from scripts.core.lawgokr_committee import collect_items

TARGETS = ("iaciac", "eiac")


async def fetch_urls(start_url: str, max_pages_arg: int | None):
    """start_url 은 쓰지 않는다(호출 계약 유지용)."""
    return await asyncio.to_thread(collect_items, TARGETS, max_pages=max_pages_arg)
