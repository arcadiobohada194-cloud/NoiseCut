"""配置加载器、提示词模板渲染与规则集评测回归测试。"""

from __future__ import annotations

import pytest

from app.config_loader import load_config
from scripts.eval_rules import EVAL_DATASET, run_evaluation


def test_config_loader_defaults_and_prompt_rendering(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WECHAT_RSS_URLS", "http://127.0.0.1:8001/a.rss,http://127.0.0.1:8001/b.rss")
    monkeypatch.setenv("WECHAT_RSS_TOKEN", "secret-token")

    cfg = load_config()
    assert cfg.site["en_name"] == "NoiseCut"
    assert cfg.site["eyebrow"] == "ACTIVE_FILTER // NOISECUT"
    assert cfg.llm.provider == "deepseek"
    assert cfg.llm.base_url == "https://api.deepseek.com"
    assert cfg.llm.model == "deepseek-chat"
    assert cfg.profile["college"] == "土木与交通工程学院"
    assert len(cfg.sources["wechat_rss"]["feeds"]) == 2
    assert cfg.sources["wechat_rss"]["token"] == "secret-token"

    rendered_prompt = cfg.load_prompt("l3_extract", render_profile=True)
    assert "深大土木与交通工程学院" in rendered_prompt
    assert "{{profile_name}}" not in rendered_prompt
    assert "evidence_quote" in rendered_prompt


def test_config_loader_szu_board_and_wechat_cookie_injection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SZU_BOARD_COOKIE", "'ASPSESSIONID=abc123; sid=xyz'")
    monkeypatch.setenv("WECHAT_MP_COOKIE", '"ua_id=123; slave_sid=456"')

    cfg = load_config()
    assert cfg.szu_board_cookie == "ASPSESSIONID=abc123; sid=xyz"
    assert cfg.sources["szu_board"]["headers"]["Cookie"] == "ASPSESSIONID=abc123; sid=xyz"
    assert cfg.wechat_mp_cookie == "ua_id=123; slave_sid=456"
    assert cfg.sources["wechat_rss"]["mp_cookie"] == "ua_id=123; slave_sid=456"


def test_eval_rules_dataset_metrics() -> None:
    assert len(EVAL_DATASET) >= 24
    metrics = run_evaluation(verbose=False)
    assert metrics["recall"] == 1.0
    assert metrics["accuracy"] >= 0.95
