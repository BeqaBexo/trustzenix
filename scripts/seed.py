"""`make seed`: demo café, merchants, signed mandate with a bound test card, 560 GEL already spent."""

from __future__ import annotations

import asyncio
import sys

from control_plane import db
from control_plane.config import get_settings
from control_plane.context import build_context, set_context
from control_plane.seed import http_enter_card, reset, seed


async def main(do_reset: bool) -> None:
    settings = get_settings()
    db.configure(settings.database_url)
    ctx = build_context(settings)
    set_context(ctx)
    enter = http_enter_card if settings.payment_provider == "mock" else None
    result = await (reset if do_reset else seed)(ctx, enter)
    print(f"seed: {result}")
    if result.get("approval_url") and result.get("status") != "active":
        print(f"Bind the card here, then open the app: {result['approval_url']}")
    await db.dispose()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main("--reset" in sys.argv))
