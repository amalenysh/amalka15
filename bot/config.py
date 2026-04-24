from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import List, Optional

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator


class DateRange(BaseModel):
    start: date
    end: date

    @field_validator("end")
    @classmethod
    def _end_after_start(cls, v, info):
        start = info.data.get("start")
        if start and v < start:
            raise ValueError(f"end {v} is before start {start}")
        return v

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end


class VFSConfig(BaseModel):
    country_code: str
    mission_code: str
    base_url: str
    login_url: str
    dashboard_url: str
    center_name: str
    visa_category_keywords: List[str]


class PollConfig(BaseModel):
    interval_seconds: int = 25
    jitter_seconds: int = 15
    max_per_hour: int = 140


class SessionConfig(BaseModel):
    keepalive_minutes: int = 8
    relogin_after_minutes: int = 120
    storage_state_path: str = "state/storage_state.json"


class BookingConfig(BaseModel):
    auto_book: bool = True
    screenshot_on_error: bool = True
    screenshot_on_success: bool = True


class Selectors(BaseModel):
    login_email: str
    login_password: str
    login_submit: str
    schedule_appointment_btn: str
    center_dropdown: str
    category_dropdown: str
    subcategory_dropdown: str
    continue_btn: str
    calendar_day_available: str
    time_slot_available: str
    confirm_btn: str


class Endpoints(BaseModel):
    availability: str = ""
    availability_method: str = "POST"


class AppConfig(BaseModel):
    vfs: VFSConfig
    targets: List[DateRange]
    poll: PollConfig
    session: SessionConfig
    booking: BookingConfig
    selectors: Selectors
    endpoints: Endpoints

    def is_target_date(self, d: date) -> bool:
        return any(r.contains(d) for r in self.targets)


class Applicant(BaseModel):
    first_name: str
    last_name: str
    date_of_birth: date
    gender: str
    nationality: str
    passport_number: str
    passport_issue_date: date
    passport_expiry_date: date
    passport_issuing_authority: str
    email: str
    phone: str
    preferred_subcategories: List[str] = Field(default_factory=list)


class Secrets(BaseModel):
    vfs_email: str
    vfs_password: str
    captcha_service: str
    captcha_api_key: str
    telegram_bot_token: Optional[str]
    telegram_chat_id: Optional[str]
    proxy_url: Optional[str]
    log_level: str = "INFO"
    headless: bool = True


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return AppConfig(**raw)


def load_applicant(path: str | Path = "applicant.yaml") -> Applicant:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return Applicant(**raw)


def load_secrets(path: str | Path = ".env") -> Secrets:
    load_dotenv(path)

    def _req(k: str) -> str:
        v = os.getenv(k)
        if not v:
            raise RuntimeError(f"Missing required env var: {k}")
        return v

    return Secrets(
        vfs_email=_req("VFS_EMAIL"),
        vfs_password=_req("VFS_PASSWORD"),
        captcha_service=os.getenv("CAPTCHA_SERVICE", "2captcha"),
        captcha_api_key=_req("CAPTCHA_API_KEY"),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID") or None,
        proxy_url=os.getenv("PROXY_URL") or None,
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        headless=os.getenv("HEADLESS", "true").lower() == "true",
    )
