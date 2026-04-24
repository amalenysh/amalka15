from __future__ import annotations

import asyncio
import logging
import random
import signal
import sys
from datetime import datetime, timezone

import structlog

from bot.booker import Booker
from bot.captcha import CaptchaSolver
from bot.config import load_applicant, load_config, load_secrets
from bot.notifier import Notifier
from bot.poller import SessionExpired, SlotPoller
from bot.session import VFSSession
from bot.storage import Storage


def setup_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO), format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.dev.ConsoleRenderer(),
        ]
    )


log = structlog.get_logger("main")


async def run():
    cfg = load_config("config.yaml")
    secrets = load_secrets(".env")
    applicant = load_applicant("applicant.yaml")

    setup_logging(secrets.log_level)

    storage = Storage("state/bot.db")
    notifier = Notifier(secrets.telegram_bot_token, secrets.telegram_chat_id)
    solver = CaptchaSolver(secrets.captcha_api_key)

    await notifier.send(
        f"VFS booking bot started.\n"
        f"Center: {cfg.vfs.center_name}\n"
        f"Targets: {', '.join(f'{r.start}—{r.end}' for r in cfg.targets)}"
    )

    shutdown = asyncio.Event()

    def _stop(*_):
        log.info("signal.shutdown")
        shutdown.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_event_loop().add_signal_handler(sig, _stop)
        except NotImplementedError:
            pass

    while not shutdown.is_set():
        if storage.has_successful_booking():
            log.info("main.already_booked")
            await notifier.send("Booking already succeeded earlier; exiting.")
            return

        try:
            async with VFSSession(cfg, secrets, solver) as session:
                await session.ensure_logged_in()
                await notifier.send("Session established.")

                # keepalive-цикл: один поллер, время от времени перезаход в dashboard
                last_relogin = datetime.now(timezone.utc)
                while not shutdown.is_set():
                    headers = await session.get_auth_headers()
                    async with SlotPoller(cfg, cfg.session.storage_state_path, extra_headers=headers) as poller:
                        for _ in range(max(1, cfg.session.keepalive_minutes * 60
                                            // max(1, cfg.poll.interval_seconds))):
                            if shutdown.is_set():
                                break
                            try:
                                dates = await poller.check()
                            except SessionExpired:
                                log.info("main.session_expired")
                                storage.log_poll("session_expired")
                                break

                            if dates:
                                storage.log_poll("found", found_dates=",".join(d.isoformat() for d in dates))
                                await notifier.send(
                                    f"Found slots: {', '.join(d.isoformat() for d in dates)} — attempting to book."
                                )
                                if cfg.booking.auto_book:
                                    booker = Booker(cfg, applicant, session, solver)
                                    for d in dates:
                                        result = await booker.book(d)
                                        storage.log_booking(
                                            result.date, result.time,
                                            "success" if result.success else "failed",
                                            reference=result.reference, error=result.error,
                                        )
                                        if result.success:
                                            await notifier.send(
                                                f"✅ BOOKED {result.date} {result.time or ''} "
                                                f"ref={result.reference or 'n/a'}"
                                            )
                                            shutdown.set()
                                            return
                                        else:
                                            await notifier.send(
                                                f"❌ Book attempt for {result.date} failed: {result.error}"
                                            )
                            else:
                                storage.log_poll("empty")

                            delay = cfg.poll.interval_seconds + random.uniform(
                                0, cfg.poll.jitter_seconds
                            )
                            await asyncio.sleep(delay)

                        # окно keepalive истекло — освежаем страницу
                        try:
                            await session.page.goto(cfg.vfs.dashboard_url, wait_until="domcontentloaded", timeout=20_000)
                        except Exception as e:
                            log.warning("main.keepalive.failed", error=str(e))
                            break

                        if (datetime.now(timezone.utc) - last_relogin).total_seconds() / 60 \
                                > cfg.session.relogin_after_minutes:
                            break  # выходим из внутреннего цикла → сессия пересоздастся
        except Exception as e:
            log.exception("main.session.crashed")
            storage.log_poll("crash", error=str(e))
            await notifier.send(f"Session crashed: {e}. Restarting in 30s.")
            await asyncio.sleep(30)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        sys.exit(0)
