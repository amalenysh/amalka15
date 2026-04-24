from __future__ import annotations

import asyncio
import re
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import structlog
from playwright.async_api import Page, TimeoutError as PWTimeout

from .captcha import CaptchaSolver
from .config import AppConfig, Applicant
from .session import VFSSession


log = structlog.get_logger(__name__)


class BookingResult:
    def __init__(self, success: bool, date_: str, time: Optional[str] = None,
                 reference: Optional[str] = None, error: Optional[str] = None):
        self.success = success
        self.date = date_
        self.time = time
        self.reference = reference
        self.error = error


class Booker:
    """Выполняет сценарий бронирования слота.

    Предположения:
      1. Сессия `VFSSession` уже залогинена.
      2. `target_date` — дата, которую вернул poller и которая подходит под targets.
      3. Форма заявителя будет заполнена один раз; личные данные берутся из applicant.yaml.
    """

    def __init__(self, cfg: AppConfig, applicant: Applicant, session: VFSSession, solver: CaptchaSolver):
        self.cfg = cfg
        self.applicant = applicant
        self.session = session
        self.solver = solver

    async def book(self, target_date: date) -> BookingResult:
        page = self.session.page
        try:
            await self._goto_schedule(page)
            await self._select_center_and_category(page)
            chosen_time = await self._pick_date_and_time(page, target_date)
            await self._fill_applicant_form(page)
            await self._submit_with_captcha(page)
            ref = await self._read_confirmation(page)

            if self.cfg.booking.screenshot_on_success:
                await self._screenshot(page, f"success-{target_date.isoformat()}")

            return BookingResult(
                success=True, date_=target_date.isoformat(), time=chosen_time, reference=ref
            )
        except Exception as e:
            log.exception("booker.failed", date=target_date.isoformat())
            if self.cfg.booking.screenshot_on_error:
                await self._screenshot(page, f"error-{target_date.isoformat()}")
            return BookingResult(
                success=False, date_=target_date.isoformat(), error=f"{type(e).__name__}: {e}"
            )

    async def _goto_schedule(self, page: Page) -> None:
        await page.goto(self.cfg.vfs.dashboard_url, wait_until="domcontentloaded", timeout=30_000)
        await page.click(self.cfg.selectors.schedule_appointment_btn, timeout=10_000)

    async def _select_center_and_category(self, page: Page) -> None:
        await self._select_option(page, self.cfg.selectors.center_dropdown, self.cfg.vfs.center_name)

        # visa_category: берём первую опцию, попадающую под ключевые слова
        await page.click(self.cfg.selectors.category_dropdown, timeout=5_000)
        category = await self._pick_option_by_keywords(page, self.cfg.vfs.visa_category_keywords)
        if not category:
            raise RuntimeError("no matching visa category found")

        # subcategory: приоритет из applicant.preferred_subcategories
        try:
            await page.click(self.cfg.selectors.subcategory_dropdown, timeout=5_000)
            chosen = await self._pick_option_by_keywords(page, self.applicant.preferred_subcategories)
            if not chosen:
                log.warning("booker.subcategory.no_match", preferred=self.applicant.preferred_subcategories)
        except PWTimeout:
            log.info("booker.subcategory.absent")

        await page.click(self.cfg.selectors.continue_btn, timeout=10_000)

    async def _select_option(self, page: Page, dropdown_sel: str, option_text: str) -> None:
        await page.click(dropdown_sel, timeout=5_000)
        # Material-style dropdown
        opt = page.locator(f'mat-option:has-text("{option_text}")').first
        try:
            await opt.click(timeout=3_000)
            return
        except PWTimeout:
            pass
        # Fallback: обычный <select>
        await page.select_option(dropdown_sel, label=option_text)

    async def _pick_option_by_keywords(self, page: Page, keywords: list[str]) -> Optional[str]:
        options = page.locator('mat-option, [role="option"], option')
        count = await options.count()
        for i in range(count):
            text = (await options.nth(i).inner_text()).strip()
            low = text.lower()
            if any(k.lower() in low for k in keywords):
                try:
                    await options.nth(i).click(timeout=2_000)
                except PWTimeout:
                    continue
                return text
        return None

    async def _pick_date_and_time(self, page: Page, target: date) -> Optional[str]:
        # Календарь может требовать перелистывания, пока не увидим нужный месяц.
        for _ in range(6):
            if await self._date_cell_visible(page, target):
                break
            nxt = page.locator('button[aria-label*="Next"], .next, .mat-calendar-next-button').first
            try:
                await nxt.click(timeout=2_000)
            except PWTimeout:
                break

        await self._click_date_cell(page, target)

        # Тайм-слот: берём первый доступный
        slots = page.locator(self.cfg.selectors.time_slot_available)
        await slots.first.wait_for(state="visible", timeout=10_000)
        chosen_time = (await slots.first.inner_text()).strip()
        await slots.first.click()
        return chosen_time

    async def _date_cell_visible(self, page: Page, target: date) -> bool:
        sel = self.cfg.selectors.calendar_day_available
        cells = page.locator(sel)
        count = await cells.count()
        for i in range(count):
            aria = await cells.nth(i).get_attribute("aria-label") or ""
            if self._aria_matches_date(aria, target):
                return True
        return False

    async def _click_date_cell(self, page: Page, target: date) -> None:
        sel = self.cfg.selectors.calendar_day_available
        cells = page.locator(sel)
        count = await cells.count()
        for i in range(count):
            aria = await cells.nth(i).get_attribute("aria-label") or ""
            if self._aria_matches_date(aria, target):
                await cells.nth(i).click()
                return
        raise RuntimeError(f"date cell not found for {target.isoformat()}")

    @staticmethod
    def _aria_matches_date(aria: str, target: date) -> bool:
        # Material calendar: aria-label обычно "April 28, 2026"
        try:
            parsed = datetime.strptime(aria.strip(), "%B %d, %Y").date()
            return parsed == target
        except ValueError:
            pass
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", aria)
        if m:
            y, mo, d = map(int, m.groups())
            return date(y, mo, d) == target
        return False

    async def _fill_applicant_form(self, page: Page) -> None:
        a = self.applicant
        pairs = [
            ('input[formcontrolname="firstName"], input[name*="first"]', a.first_name),
            ('input[formcontrolname="lastName"], input[name*="last"]', a.last_name),
            ('input[formcontrolname="passportNumber"], input[name*="passport"]', a.passport_number),
            ('input[formcontrolname="email"], input[type="email"]', a.email),
            ('input[formcontrolname="phone"], input[type="tel"]', a.phone),
            ('input[formcontrolname="dateOfBirth"]', a.date_of_birth.isoformat()),
            ('input[formcontrolname="passportIssueDate"]', a.passport_issue_date.isoformat()),
            ('input[formcontrolname="passportExpiryDate"]', a.passport_expiry_date.isoformat()),
            ('input[formcontrolname="passportIssuingAuthority"]', a.passport_issuing_authority),
        ]
        for sel, value in pairs:
            try:
                await page.fill(sel, value, timeout=2_000)
            except PWTimeout:
                log.warning("booker.form.field_missing", sel=sel)

        # Gender — часто радио-кнопки
        try:
            await page.click(f'input[value="{a.gender}"], mat-radio-button[value="{a.gender}"]', timeout=2_000)
        except PWTimeout:
            pass

        try:
            await self._select_option(page, '[formcontrolname="nationality"]', a.nationality)
        except (PWTimeout, Exception):
            pass

    async def _submit_with_captcha(self, page: Page) -> None:
        # reCAPTCHA перед финальным submit
        from .session import VFSSession as _VS
        sitekey = await _VS._find_recaptcha_sitekey(page)
        if sitekey:
            log.info("booker.captcha.detected", sitekey=sitekey)
            token = await asyncio.to_thread(
                self.solver.solve_recaptcha_v2, sitekey, page.url, True
            )
            await page.evaluate(
                "(t) => { const el = document.getElementById('g-recaptcha-response'); if (el) el.value = t; }",
                token,
            )

        await page.click(self.cfg.selectors.confirm_btn, timeout=10_000)
        await page.wait_for_load_state("domcontentloaded", timeout=30_000)

    async def _read_confirmation(self, page: Page) -> Optional[str]:
        # Попытка извлечь reference number из текста страницы.
        try:
            body = await page.inner_text("body", timeout=5_000)
        except PWTimeout:
            return None
        m = re.search(r"(Reference|Booking|Confirmation)\s*(No|Number|#)?[\s:]+([A-Z0-9-]{6,})", body, re.I)
        return m.group(3) if m else None

    async def _screenshot(self, page: Page, name: str) -> None:
        try:
            Path("screenshots").mkdir(exist_ok=True)
            await page.screenshot(path=f"screenshots/{name}-{int(datetime.now().timestamp())}.png", full_page=True)
        except Exception as e:
            log.warning("booker.screenshot.failed", error=str(e))
