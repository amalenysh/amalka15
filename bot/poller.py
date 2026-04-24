from __future__ import annotations

import json
import random
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

import httpx
import structlog

from .config import AppConfig


log = structlog.get_logger(__name__)


class SlotPoller:
    """Быстрый HTTP-поллер доступности слотов.

    Поскольку VFS часто меняет API, эндпоинт и payload описаны в config.yaml +
    обнаруживаются через discover.py. Метод `check()` возвращает список доступных
    дат, попадающих в target-диапазоны пользователя.
    """

    def __init__(self, cfg: AppConfig, storage_state_path: str | Path, extra_headers: Optional[dict] = None):
        self.cfg = cfg
        self.storage_state_path = Path(storage_state_path)
        self.extra_headers = extra_headers or {}
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "SlotPoller":
        cookies = self._load_cookies()
        self._client = httpx.AsyncClient(
            base_url=self.cfg.vfs.base_url,
            cookies=cookies,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Origin": self.cfg.vfs.base_url,
                "Referer": self.cfg.vfs.dashboard_url,
                **self.extra_headers,
            },
            timeout=httpx.Timeout(15.0, connect=5.0),
            http2=True,
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._client:
            await self._client.aclose()

    def _load_cookies(self) -> dict:
        if not self.storage_state_path.exists():
            return {}
        data = json.loads(self.storage_state_path.read_text())
        return {c["name"]: c["value"] for c in data.get("cookies", [])}

    async def check(self) -> List[date]:
        if not self.cfg.endpoints.availability:
            log.warning("poller.endpoint.empty", hint="run discover.py to fill config.endpoints.availability")
            return []

        payload = {
            "countryCode": self.cfg.vfs.country_code,
            "missionCode": self.cfg.vfs.mission_code,
            "centerName": self.cfg.vfs.center_name,
        }

        method = self.cfg.endpoints.availability_method.upper()
        try:
            if method == "GET":
                r = await self._client.get(self.cfg.endpoints.availability, params=payload)
            else:
                r = await self._client.post(self.cfg.endpoints.availability, json=payload)
        except httpx.HTTPError as e:
            log.warning("poller.http.error", error=str(e))
            return []

        if r.status_code == 401:
            log.warning("poller.unauthorized", hint="session expired, trigger relogin")
            raise SessionExpired()

        if r.status_code >= 400:
            log.warning("poller.bad_status", status=r.status_code, body=r.text[:200])
            return []

        try:
            data = r.json()
        except json.JSONDecodeError:
            log.warning("poller.non_json", body=r.text[:200])
            return []

        dates = self._extract_dates(data)
        matched = [d for d in dates if self.cfg.is_target_date(d)]
        if matched:
            log.info("poller.slots.matched", dates=[d.isoformat() for d in matched])
        return matched

    @staticmethod
    def _extract_dates(data) -> List[date]:
        """Достаёт даты из ответа VFS. Структуру API может потребоваться подправить после discover.py."""
        out: List[date] = []

        def _walk(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if isinstance(v, str) and _looks_like_date(v):
                        try:
                            out.append(datetime.fromisoformat(v[:10]).date())
                        except ValueError:
                            pass
                    else:
                        _walk(v)
            elif isinstance(node, list):
                for item in node:
                    _walk(item)

        _walk(data)
        return sorted(set(out))


def _looks_like_date(s: str) -> bool:
    return len(s) >= 10 and s[4] == "-" and s[7] == "-"


class SessionExpired(Exception):
    pass
