"""
Запустите один раз перед боевым запуском бота:
    python discover.py

Откроется Chromium (не headless), нужно вручную залогиниться на VFS
и дойти до экрана выбора даты. Скрипт запишет все XHR в
state/xhr_log.jsonl и storage state в state/storage_state.json.

По логу вы найдёте:
    1. POST/GET-запрос возвращающий список доступных дат
    2. Его точный путь → впишете в config.yaml → endpoints.availability
    3. Поля payload/ответа → при необходимости поправите poller._extract_dates
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from bot.config import load_config, load_secrets


async def main():
    cfg = load_config("config.yaml")
    secrets = load_secrets(".env")

    Path("state").mkdir(exist_ok=True)
    log_path = Path("state/xhr_log.jsonl")
    log_f = log_path.open("w", encoding="utf-8")

    async with async_playwright() as pw:
        launch_kwargs = {"headless": False}
        if secrets.proxy_url:
            launch_kwargs["proxy"] = {"server": secrets.proxy_url}
        browser = await pw.chromium.launch(**launch_kwargs)
        context = await browser.new_context(locale="en-US")

        async def on_response(resp):
            url = resp.url
            if not url.startswith(cfg.vfs.base_url):
                return
            ctype = resp.headers.get("content-type", "")
            if "json" not in ctype:
                return
            try:
                body = await resp.text()
            except Exception:
                body = ""
            entry = {
                "ts": datetime.utcnow().isoformat(),
                "method": resp.request.method,
                "url": url,
                "status": resp.status,
                "request_body": resp.request.post_data,
                "response_preview": body[:2000],
            }
            log_f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            log_f.flush()
            print(f"[{resp.request.method}] {resp.status} {url}")

        context.on("response", on_response)

        page = await context.new_page()
        await page.goto(cfg.vfs.login_url)

        print(
            "\n"
            "Manually: login and navigate to the booking calendar.\n"
            "When you see the calendar with available days, press Enter here."
        )
        await asyncio.get_event_loop().run_in_executor(None, input)

        state_path = cfg.session.storage_state_path
        Path(state_path).parent.mkdir(parents=True, exist_ok=True)
        await context.storage_state(path=state_path)
        print(f"Saved storage state to {state_path}")
        print(f"XHR log: {log_path}")

        log_f.close()
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
