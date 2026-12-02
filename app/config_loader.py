"""全局配置与提示词加载模块。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class LLMConfig:
    """大模型客户端配置（默认 DeepSeek，兼容 OpenAI SDK）。"""

    provider: str = "deepseek"
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    api_key: str = ""
    timeout: int = 60

    @property
    def is_configured(self) -> bool:
        key = (self.api_key or "").strip()
        if not key:
            return False
        lowered = key.lower()
        return not any(
            marker in lowered
            for marker in ("your_api_key", "your-api-key", "changeme", "placeholder")
        )


@dataclass
class SMTPConfig:
    """SMTP 邮件推送配置（重点适配 QQ 邮箱 465 SSL + 微信「QQ邮箱提醒」）。"""

    host: str = "smtp.qq.com"
    port: int = 465
    user: str = ""
    password: str = ""
    to_addr: str = ""

    @property
    def effective_to(self) -> str:
        return (self.to_addr or self.user or "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(
            (self.host or "").strip()
            and (self.user or "").strip()
            and (self.password or "").strip()
            and self.effective_to
        )


DEFAULT_SITE_CONFIG: dict[str, str] = {
    "app_name": "NoiseCut · 降噪台",
    "en_name": "NoiseCut",
    "eyebrow": "ACTIVE_FILTER // NOISECUT",
    "ribbon_tag": "TELEMETRY // LIVE",
    "ribbon_title": "NoiseCut · 自动化多源信息抓取与三级漏斗降噪工作台",
    "page_title": "NoiseCut · 主动降噪信息监控台",
    "subtitle": "多源增量抓取 · L1/L2/LLM 三级漏斗降噪 · 自定义关注词预警与个人星标日历",
    "sender_name": "NoiseCut 降噪台",
    "digest_prefix": "NoiseCut 重要通知速递",
    "calendar_name": "NoiseCut 重要通知与截止日历",
    "starred_calendar_name": "NoiseCut · 我的个人星标日历",
}


@dataclass
class AppConfig:
    """应用全量配置对象。"""

    project_root: Path
    config_dir: Path
    database_url: str
    llm: LLMConfig
    site: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_SITE_CONFIG))
    profile: dict[str, Any] = field(default_factory=dict)
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    keywords: dict[str, Any] = field(default_factory=dict)
    wecom_webhook_url: str = ""
    pushplus_token: str = ""
    serverchan_sendkey: str = ""
    smtp: SMTPConfig = field(default_factory=SMTPConfig)
    wechat_rss_urls: list[str] = field(default_factory=list)
    wechat_rss_token: str = ""
    wechat_weread_book_ids: list[str] = field(default_factory=list)
    wechat_mp_token: str = ""
    wechat_mp_cookie: str = ""
    wechat_mp_accounts: list[str] = field(default_factory=list)
    szu_board_cookie: str = ""
    log_level: str = "INFO"

    def get_source_config(self, source_id: str) -> dict[str, Any]:
        if source_id not in self.sources:
            raise KeyError(f"Unknown source_id: {source_id}")
        return self.sources[source_id]

    def load_prompt(
        self,
        prompt_name: str,
        render_profile: bool = True,
        grade_context: str | None = None,
        major_context: str | None = None,
        custom_keywords_context: str | None = None,
    ) -> str:
        """读取 config/prompts/<prompt_name>.md，并可选注入受众画像、年级、专业与自定义关键词偏好。"""
        filename = prompt_name if prompt_name.endswith(".md") else f"{prompt_name}.md"
        prompt_path = self.config_dir / "prompts" / filename
        if not prompt_path.exists():
            raise FileNotFoundError(f"Prompt file not found: {prompt_path}")
        text = prompt_path.read_text(encoding="utf-8")
        if render_profile and self.profile:
            replacements = {
                "{{profile_name}}": str(self.profile.get("name", "")),
                "{{school}}": str(self.profile.get("school", "")),
                "{{college}}": str(self.profile.get("college", "")),
                "{{majors}}": "、".join(self.profile.get("majors", [])),
                "{{student_levels}}": "、".join(self.profile.get("student_levels", [])),
                "{{focus_topics}}": "；".join(self.profile.get("focus_topics", [])),
                "{{excluded_audiences}}": "；".join(
                    self.profile.get("excluded_audiences", [])
                ),
            }
            for placeholder, value in replacements.items():
                text = text.replace(placeholder, value)
        grade_text = (
            grade_context
            if grade_context
            else "当前为全年级通用模式（同时兼顾深大土木本科大一～大四及研究生研一～研三）。"
        )
        major_text = (
            major_context
            if major_context
            else "当前未限定单一细分专业，请对土木与交通工程学院下属各专业通知一视同仁。"
        )
        custom_kw_text = (
            custom_keywords_context
            if custom_keywords_context
            else "当前未配置自定义重点监控关键词。"
        )
        text = text.replace("{{grade_context}}", grade_text)
        text = text.replace("{{major_context}}", major_text)
        text = text.replace("{{custom_keywords_context}}", custom_kw_text)
        return text


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def _resolve_database_url(raw_url: str, project_root: Path) -> str:
    """将相对 SQLite 路径解析为基于项目根目录的稳定路径。"""
    if raw_url.startswith("sqlite:///") and not raw_url.startswith("sqlite:///:memory:"):
        rel_path = raw_url[len("sqlite:///") :]
        path_obj = Path(rel_path)
        if not path_obj.is_absolute():
            abs_path = (project_root / path_obj).resolve()
            return f"sqlite:///{abs_path.as_posix()}"
    return raw_url


def load_config(
    config_dir: Path | str | None = None,
    env_file: Path | str | None = None,
    project_root: Path | str | None = None,
    reload_env: bool = False,
) -> AppConfig:
    """加载 .env 与 config/*.yaml 配置（reload_env=True 时可热加载最新 .env）。"""
    root = Path(project_root).resolve() if project_root else PROJECT_ROOT
    cfg_dir = Path(config_dir).resolve() if config_dir else (root / "config")
    dotenv_path = Path(env_file).resolve() if env_file else (root / ".env")
    if dotenv_path.exists():
        load_dotenv(dotenv_path, override=reload_env)

    site_raw = _read_yaml(cfg_dir / "site.yaml")
    profile_raw = _read_yaml(cfg_dir / "profile.yaml")
    sources_raw = _read_yaml(cfg_dir / "sources.yaml")
    keywords_raw = _read_yaml(cfg_dir / "keywords.yaml")

    site_cfg = dict(DEFAULT_SITE_CONFIG)
    site_section = site_raw.get("site", site_raw)
    if isinstance(site_section, dict):
        for k, v in site_section.items():
            if v is not None and str(v).strip():
                site_cfg[str(k)] = str(v).strip()

    profile = profile_raw.get("profile", profile_raw)
    sources = dict(sources_raw.get("sources", sources_raw))

    provider = os.getenv("LLM_PROVIDER", "deepseek").strip() or "deepseek"
    base_url = os.getenv("LLM_BASE_URL", "https://api.deepseek.com").strip()
    model = os.getenv("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    api_key = (
        os.getenv("DEEPSEEK_API_KEY", "").strip()
        if provider.lower() == "deepseek"
        else ""
    ) or os.getenv("LLM_API_KEY", "").strip()
    timeout_str = os.getenv("LLM_TIMEOUT", "60").strip()
    try:
        llm_timeout = int(timeout_str)
    except ValueError:
        llm_timeout = 60

    llm_cfg = LLMConfig(
        provider=provider,
        base_url=base_url or "https://api.deepseek.com",
        model=model,
        api_key=api_key,
        timeout=llm_timeout,
    )

    wechat_rss_urls_raw = os.getenv("WECHAT_RSS_URLS", "").strip()
    wechat_rss_urls = [
        item.strip() for item in wechat_rss_urls_raw.split(",") if item.strip()
    ]
    wechat_rss_token = os.getenv("WECHAT_RSS_TOKEN", "").strip()
    wechat_weread_book_ids_raw = os.getenv("WECHAT_WEREAD_BOOK_IDS", "").strip()
    wechat_weread_book_ids = [
        item.strip() for item in wechat_weread_book_ids_raw.split(",") if item.strip()
    ]
    wechat_mp_token = os.getenv("WECHAT_MP_TOKEN", "").strip()
    wechat_mp_cookie = os.getenv("WECHAT_MP_COOKIE", "").strip().strip("'\"")
    wechat_mp_accounts_raw = os.getenv("WECHAT_MP_ACCOUNTS", "").strip()
    wechat_mp_accounts = [
        item.strip() for item in wechat_mp_accounts_raw.split(",") if item.strip()
    ]
    szu_board_cookie = os.getenv("SZU_BOARD_COOKIE", "").strip().strip("'\"")

    if "szu_board" in sources and szu_board_cookie:
        board_cfg = dict(sources["szu_board"])
        board_headers = dict(board_cfg.get("headers") or {})
        board_headers["Cookie"] = szu_board_cookie
        board_cfg["headers"] = board_headers
        sources["szu_board"] = board_cfg

    if "wechat_rss" in sources:
        wechat_cfg = dict(sources["wechat_rss"])
        if wechat_rss_urls:
            wechat_cfg["feeds"] = [
                {"name": f"公众号订阅-{idx + 1}", "url": url}
                for idx, url in enumerate(wechat_rss_urls)
            ]
        if wechat_rss_token:
            wechat_cfg["token"] = wechat_rss_token
        if wechat_weread_book_ids:
            wechat_cfg["weread_book_ids"] = wechat_weread_book_ids
        if wechat_mp_token:
            wechat_cfg["mp_token"] = wechat_mp_token
        if wechat_mp_cookie:
            wechat_cfg["mp_cookie"] = wechat_mp_cookie
        if wechat_mp_accounts:
            wechat_cfg["mp_accounts"] = wechat_mp_accounts
        sources["wechat_rss"] = wechat_cfg

    raw_db_url = os.getenv("DATABASE_URL", "sqlite:///data/notices.db").strip()
    database_url = _resolve_database_url(raw_db_url, root)

    smtp_port_raw = os.getenv("SMTP_PORT", "465").strip()
    try:
        smtp_port = int(smtp_port_raw)
    except ValueError:
        smtp_port = 465

    smtp_cfg = SMTPConfig(
        host=os.getenv("SMTP_HOST", "smtp.qq.com").strip() or "smtp.qq.com",
        port=smtp_port,
        user=os.getenv("SMTP_USER", "").strip(),
        password=os.getenv("SMTP_PASSWORD", "").strip(),
        to_addr=os.getenv("SMTP_TO", "").strip(),
    )

    return AppConfig(
        project_root=root,
        config_dir=cfg_dir,
        database_url=database_url,
        llm=llm_cfg,
        site=site_cfg,
        profile=profile,
        sources=sources,
        keywords=keywords_raw,
        wecom_webhook_url=os.getenv("WECOM_WEBHOOK_URL", "").strip(),
        pushplus_token=os.getenv("PUSHPLUS_TOKEN", "").strip(),
        serverchan_sendkey=os.getenv("SERVERCHAN_SENDKEY", "").strip(),
        smtp=smtp_cfg,
        wechat_rss_urls=wechat_rss_urls,
        wechat_rss_token=wechat_rss_token,
        wechat_weread_book_ids=wechat_weread_book_ids,
        wechat_mp_token=wechat_mp_token,
        wechat_mp_cookie=wechat_mp_cookie,
        wechat_mp_accounts=wechat_mp_accounts,
        szu_board_cookie=szu_board_cookie,
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
    )
