from __future__ import annotations

import structlog
from twocaptcha import TwoCaptcha


log = structlog.get_logger(__name__)


class CaptchaSolver:
    """Обёртка над 2captcha. Для anti-captcha API совместим, достаточно заменить модуль."""

    def __init__(self, api_key: str, default_timeout: int = 120):
        self.solver = TwoCaptcha(api_key, defaultTimeout=default_timeout, pollingInterval=3)

    def solve_recaptcha_v2(self, sitekey: str, url: str, invisible: bool = False) -> str:
        log.info("captcha.solve.recaptcha_v2", sitekey=sitekey, invisible=invisible)
        result = self.solver.recaptcha(sitekey=sitekey, url=url, invisible=1 if invisible else 0)
        token = result["code"]
        log.info("captcha.solved.recaptcha_v2", captcha_id=result.get("captchaId"))
        return token

    def solve_recaptcha_v3(self, sitekey: str, url: str, action: str = "verify", min_score: float = 0.7) -> str:
        log.info("captcha.solve.recaptcha_v3", sitekey=sitekey, action=action)
        result = self.solver.recaptcha(
            sitekey=sitekey, url=url, version="v3", action=action, score=min_score
        )
        return result["code"]

    def solve_hcaptcha(self, sitekey: str, url: str) -> str:
        log.info("captcha.solve.hcaptcha", sitekey=sitekey)
        result = self.solver.hcaptcha(sitekey=sitekey, url=url)
        return result["code"]

    def report_bad(self, captcha_id: str) -> None:
        try:
            self.solver.report(captcha_id, False)
        except Exception as e:
            log.warning("captcha.report_bad.failed", error=str(e))
