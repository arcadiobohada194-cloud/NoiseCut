"""L2 本地正反向关键词加权与正则打分引擎。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.collectors.base import FetchedNotice
from app.pipeline.grade_profile import (
    CUSTOM_KEYWORD_L2_BODY_BONUS,
    CUSTOM_KEYWORD_L2_TITLE_BONUS,
    MAJOR_L2_BONUS,
    evaluate_custom_keywords,
    evaluate_major_relevance,
)


@dataclass
class L2Result:
    """L2 本地规则打分结果与可解释命中明细。"""

    score: float
    threshold: float
    passed: bool
    hits: list[str] = field(default_factory=list)
    positive_score: float = 0.0
    negative_score: float = 0.0
    regex_score: float = 0.0
    bonus_score: float = 0.0


def _flatten_keyword_groups(groups: dict[str, Any]) -> list[tuple[str, float]]:
    """展平分组词典并按词长降序排序（防止短词对已命中长词重复计分）。"""
    merged: dict[str, float] = {}
    for _group_name, entries in (groups or {}).items():
        if not isinstance(entries, dict):
            continue
        for kw, weight in entries.items():
            cleaned = str(kw).strip()
            if not cleaned:
                continue
            w = float(weight)
            if cleaned not in merged or w > merged[cleaned]:
                merged[cleaned] = w
    return sorted(merged.items(), key=lambda kv: (len(kv[0]), kv[1]), reverse=True)


def _match_longest_first(
    text: str, weighted_terms: list[tuple[str, float]]
) -> list[tuple[str, float]]:
    """最长优先跨度掩码匹配：避免“结构设计竞赛”同时触发“结构设计”和“竞赛”造成虚高。"""
    if not text:
        return []
    working_lower = text.lower()
    matched: list[tuple[str, float]] = []

    for term, weight in weighted_terms:
        term_lower = term.lower()
        idx = working_lower.find(term_lower)
        if idx == -1:
            continue
        matched.append((term, weight))
        # 用占位符屏蔽已命中的所有出现位置，防止其内部子词重复计分
        working_lower = working_lower.replace(term_lower, "\x00" * len(term_lower))

    return matched


class L2RuleScorer:
    """基于 config/keywords.yaml 的 L2 本地规则打分器。"""

    def __init__(self, keywords_config: dict[str, Any]) -> None:
        l2_cfg = keywords_config.get("l2", keywords_config)
        self.default_threshold: float = float(l2_cfg.get("default_threshold", 15))
        self.source_thresholds: dict[str, float] = {
            str(k): float(v)
            for k, v in (l2_cfg.get("source_thresholds") or {}).items()
        }
        self.source_base_bonus: dict[str, float] = {
            str(k): float(v)
            for k, v in (l2_cfg.get("source_base_bonus") or {}).items()
        }
        self.positive_terms = _flatten_keyword_groups(
            l2_cfg.get("positive_keywords", {})
        )
        self.negative_terms = _flatten_keyword_groups(
            l2_cfg.get("negative_keywords", {})
        )
        self.regex_rules: list[tuple[str, re.Pattern[str], float]] = []
        for rule in l2_cfg.get("regex_rules", []) or []:
            if not isinstance(rule, dict):
                continue
            name = str(rule.get("name", "正则规则")).strip()
            pattern_str = str(rule.get("pattern", "")).strip()
            weight = float(rule.get("weight", 0))
            if pattern_str and weight != 0:
                self.regex_rules.append(
                    (name, re.compile(pattern_str, re.IGNORECASE), weight)
                )

    def get_threshold(self, source_id: str) -> float:
        return self.source_thresholds.get(source_id, self.default_threshold)

    def score(
        self,
        notice: FetchedNotice,
        *,
        l1_bonus: float = 0.0,
        l1_rules: list[str] | None = None,
        major: str = "all",
        custom_keywords: list[str] | None = None,
    ) -> L2Result:
        """计算通知 L2 综合分并返回是否通过与逐条命中明细。"""
        hits: list[str] = []
        bonus_score = 0.0

        # 1. L1 重点单位加分
        if l1_bonus:
            bonus_score += l1_bonus
            if l1_rules:
                hits.extend(l1_rules)
            else:
                hits.append(f"+{l1_bonus:g} L1单位加分")

        # 2. 信源基础加分
        src_bonus = self.source_base_bonus.get(notice.source_id, 0.0)
        if src_bonus:
            bonus_score += src_bonus
            hits.append(f"+{src_bonus:g} 信源:{notice.source_id}")

        # 2.5 当前专业相关性正向加分（仅加权，未命中零影响）
        if major and major != "all":
            major_eval = evaluate_major_relevance(
                title=notice.title or "",
                summary=notice.summary_snippet or "",
                content=notice.content_text or "",
                category=notice.channel or "",
                major=major,
            )
            if major_eval.matched:
                bonus_score += MAJOR_L2_BONUS
                terms_hint = "/".join(major_eval.matched_terms[:2])
                hits.append(f"+{MAJOR_L2_BONUS:g} 专业加权:{major_eval.short_label}({terms_hint})")

        # 2.6 用户自定义关注词强力加权（标题命中 +30，摘要/正文命中 +20）
        if custom_keywords:
            kw_eval = evaluate_custom_keywords(
                notice.title or "",
                notice.summary_snippet or "",
                notice.content_text or "",
                custom_keywords=custom_keywords,
            )
            for kw in kw_eval.title_hits:
                bonus_score += CUSTOM_KEYWORD_L2_TITLE_BONUS
                hits.append(f"+{CUSTOM_KEYWORD_L2_TITLE_BONUS:g} 自定义关注词:{kw}")
            for kw in kw_eval.body_hits:
                bonus_score += CUSTOM_KEYWORD_L2_BODY_BONUS
                hits.append(f"+{CUSTOM_KEYWORD_L2_BODY_BONUS:g} 自定义关注词:{kw}")

        # 组装待匹配文本（以标题、栏目、摘要为主，若已有正文如 RSS 则取前 1200 字辅助）
        text_parts = [
            notice.title or "",
            notice.channel or "",
            notice.summary_snippet or "",
            (notice.content_text or "")[:1200],
        ]
        combined_text = "\n".join(part for part in text_parts if part)

        # 3. 正向关键词加分
        positive_score = 0.0
        for term, weight in _match_longest_first(combined_text, self.positive_terms):
            positive_score += weight
            hits.append(f"+{weight:g} {term}")

        # 4. 正则规则加分
        regex_score = 0.0
        for name, pattern, weight in self.regex_rules:
            if pattern.search(combined_text):
                regex_score += weight
                hits.append(f"+{weight:g} 正则:{name}")

        # 5. 反向噪音词强扣分
        negative_score = 0.0
        for term, penalty in _match_longest_first(combined_text, self.negative_terms):
            negative_score += penalty
            hits.append(f"-{penalty:g} {term}")

        total_score = round(
            bonus_score + positive_score + regex_score - negative_score, 2
        )
        threshold = self.get_threshold(notice.source_id)
        passed = total_score >= threshold

        return L2Result(
            score=total_score,
            threshold=threshold,
            passed=passed,
            hits=hits,
            positive_score=positive_score,
            negative_score=negative_score,
            regex_score=regex_score,
            bonus_score=bonus_score,
        )
