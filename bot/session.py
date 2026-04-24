from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import structlog
from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PWTimeout,
    async_playwright,
)

from .captcha import CaptchaSolver
from .config import AppConfig, Secrets


log = structlog.get_logger(__name__)


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/129.0.0.0 Safari/537.36"
)


class VFSSession:
    """Играет роль «тёплой сессии»: логинится через Playwright, сохраняет cookies и token.

    После логина использовать `storage_state_path` для httpx-поллера
    и `context` для быстрого бронирования.
    """

    def __init__(self, cfg: AppConfig, secrets: Secrets, solver: CaptchaSolver):
        self.cfg = cfg
        self.secrets = secrets
        self.solver = solver
        self._pw: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._logged_in_at: Optional[datetime] = None

    async def __aenter__(self) -> "VFSSession":
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.stop()

    async def start(self) -> None:
        self._pw = await async_playwright().start()
        launch_kwargs = {"headless": self.secrets.headless}
        if self.secrets.proxy_url:
            launch_kwargs["proxy"] = {"server": self.secrets.proxy_url}
        self._browser = await self._pw.chromium.launch(**launch_kwargs)

        state_path = Path(self.cfg.session.storage_state_path)
        context_kwargs = {
            "user_agent": USER_AGENT,
            "viewport": {"width": 1366, "height": 900},
            "locale": "en-US",
            "timezone_id": "Europe/Moscow",
        }
        if state_path.exists():
            context_kwargs["storage_state"] = str(state_path)
            log.info("session.reuse_storage_state", path=str(state_path))
        self._context = await self._browser.new_context(**context_kwargs)
        await self._apply_stealth(self._context)
        self._page = await self._context.new_page()

    async def stop(self) -> None:
        try:
            if self._context:
                await self._context.close()
            if self._browser:
                await self._browser.close()
            if self._pw:
                await self._pw.stop()
        except Exception as e:
            log.warning("session.stop.error", error=str(e))

    @staticmethod
    async def _apply_stealth(ctx: BrowserContext) -> None:
        # Лёгкий встроенный stealth — снимает webdriver-флаг и пару признаков.
        await ctx.add_init_script(
            """
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'plugins', { get: () => [1,2,3,4,5] });
            Object.defineProperty(navigator, 'languages', { get: () => ['en-US','en','ru-RU','ru'] });
            window.chrome = { runtime: {} };
            """
        )

    @property
    def context(self) -> BrowserContext:
        assert self._context, "session not started"
        return self._context

    @property
    def page(self) -> Page:
        assert self._page, "session not started"
        return self._page

    def is_stale(self) -> bool:
        if self._logged_in_at is None:
            return True
        age = (datetime.now(timezone.utc) - self._logged_in_at).total_seconds() / 60
        return age > self.cfg.session.relogin_after_minutes

    async def ensure_logged_in(self) -> None:
        if not self.is_stale() and await self._looks_logged_in():
            return
        await self.login()

    async def _looks_logged_in(self) -> bool:
        try:
            await self._page.goto(self.cfg.vfs.dashboard_url, wait_until="domcontentloaded", timeout=20_000)
            # Если редиректнуло на /login — не залогинены.
            return "/login" not in self._page.url
        except PWTimeout:
            return False

    async def login(self) -> None:
        page = self._page
        cfg = self.cfg
        log.info("login.start")
        await page.goto(cfg.vfs.login_url, wait_until="domcontentloaded", timeout=45_000)

        await page.fill(cfg.selectors.login_email, self.secrets.vfs_email)
        await page.fill(cfg.selectors.login_password, self.secrets.vfs_password)

        # reCAPTCHA v2 invisible обычно решается через тот же сайткей.
        sitekey = await self._find_recaptcha_sitekey(page)
        if sitekey:
            log.info("login.captcha.detected", sitekey=sitekey)
            token = await asyncio.to_thread(
                self.solver.solve_recaptcha_v2, sitekey, page.url, True
            )
            await page.evaluate(
                """
                (token) => {
                    const el = document.getElementById('g-recaptcha-response');
                    if (el) el.value = token;
                    // Дублируем для invisible-капчи, которую дёргают из JS-колбэка.
                    window.___grecaptcha_cfg && Object.values(window.___grecaptcha_cfg.clients || {}).forEach(client => {
                        try {
                            const path = Object.keys(client).filter(k => typeof client[k] === 'object');
                            // no-op; токен ставится через скрытый textarea выше
                        } catch(e) {}
                    });
                }
                """,
                token,
            )

        async with page.expect_navigation(wait_until="domcontentloaded", timeout=45_000):
            await page.click(cfg.selectors.login_submit)

        if "/login" in page.url:
            # Часть сайтов требует ещё один клик после установки токена.
            await page.click(cfg.selectors.login_submit)
            await page.wait_for_load_state("domcontentloaded", timeout=30_000)

        if "/login" in page.url:
            raise RuntimeError("login failed: still on login page after submit")

        await self._save_state()
        self._logged_in_at = datetime.now(timezone.utc)
        log.info("login.ok", url=page.url)

    async def _save_state(self) -> None:
        path = Path(self.cfg.session.storage_state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        await self._context.storage_state(path=str(path))

    @staticmethod
    async def _find_recaptcha_sitekey(page: Page) -> Optional[str]:
        html = await page.content()
        m = re.search(r'data-sitekey="([^"]+)"', html)
        if m:
            return m.group(1)
        m = re.search(r"['\"]sitekey['\"]\s*:\s*['\"]([^'\"]+)['\"]", html)
        if m:
            return m.group(1)
        return None

    async def get_auth_headers(self) -> dict:
        """Извлекает Bearer/Anti-CSRF заголовки из localStorage/cookies, если VFS их использует."""
        try:
            token = await self._page.evaluate(
                "() => localStorage.getItem('token') || localStorage.getItem('accessToken') || ''"
            )
        except Exception:
            token = ""
        headers = {"User-Agent": USER_AGENT}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def dump_cookies_json(self) -> str:
        cookies = await self._context.cookies()
        return json.dumps(cookies)
