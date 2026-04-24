from __future__ import annotations

from typing import Optional

import structlog
from telegram import Bot
from telegram.constants import ParseMode


log = structlog.get_logger(__name__)


class Notifier:
    def __init__(self, token: Optional[str], chat_id: Optional[str]):
        self.bot = Bot(token=token) if token else None
        self.chat_id = chat_id

    @property
    def enabled(self) -> bool:
        return self.bot is not None and bool(self.chat_id)

    async def send(self, text: str) -> None:
        if not self.enabled:
            log.info("notifier.disabled", text=text)
            return
        try:
            await self.bot.send_message(chat_id=self.chat_id, text=text, parse_mode=ParseMode.HTML)
        except Exception as e:
            log.warning("notifier.send.failed", error=str(e))

    async def send_photo(self, path: str, caption: str = "") -> None:
        if not self.enabled:
            return
        try:
            with open(path, "rb") as f:
                await self.bot.send_photo(chat_id=self.chat_id, photo=f, caption=caption)
        except Exception as e:
            log.warning("notifier.photo.failed", error=str(e))
