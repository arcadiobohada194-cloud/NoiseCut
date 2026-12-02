"""L1 列表级元数据硬过滤引擎（零详情页请求）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.collectors.base import FetchedNotice
from app.pipeline.grade_profile import (
    CUSTOM_KEYWORD_L1_EXEMPT_BONUS,
    evaluate_custom_keywords,
)


@dataclass
class L1Result:
    """L1 元数据过滤判定结果。"""

    passed: bool
    score_bonus: float = 0.0
    reason: str = ""
    matched_rules: list[str] = field(default_factory=list)


class L1MetaFilter:
    """基于发文单位黑白名单与标题强后勤噪音词的 L1 硬过滤器。"""

    def __init__(self, keywords_config: dict[str, Any]) -> None:
        l1_cfg = keywords_config.get("l1", keywords_config)
        self.department_blacklist: list[str] = [
            str(item).strip()
            for item in l1_cfg.get("department_blacklist", [])
            if str(item).strip()
        ]
        self.title_hard_blacklist: list[str] = [
            str(item).strip()
            for item in l1_cfg.get("title_hard_blacklist", [])
            if str(item).strip()
        ]
        self.hard_block_exceptions: list[str] = [
            str(item).strip()
            for item in l1_cfg.get("hard_block_exceptions", [])
            if str(item).strip()
        ]
        raw_bonus = l1_cfg.get("department_whitelist_bonus", {})
        # 按关键词长度降序排序，确保优先命中更具体的部门名称
        self.department_whitelist_bonus: list[tuple[str, float]] = sorted(
            ((str(k).strip(), float(v)) for k, v in raw_bonus.items() if str(k).strip()),
            key=lambda kv: len(kv[0]),
            reverse=True,
        )

    def evaluate(
        self,
        notice: FetchedNotice,
        *,
        custom_keywords: list[str] | None = None,
    ) -> L1Result:
        """执行 L1 列表元数据判定；未通过的通知绝不发起详情页抓取。"""
        department = (notice.department or "").strip()
        title = (notice.title or "").strip()

        # 0. 用户自定义关注词标题命中豁免：跳过所有 L1 硬黑名单并给予 +15 加分
        kw_eval = evaluate_custom_keywords(title, custom_keywords=custom_keywords)
        if kw_eval.title_hits:
            hit_label = "/".join(kw_eval.title_hits[:2])
            bonus = CUSTOM_KEYWORD_L1_EXEMPT_BONUS
            rules = [f"+{bonus:g} 自定义关注词豁免:{hit_label}"]
            if department:
                for dept_kw, dept_bonus in self.department_whitelist_bonus:
                    if dept_kw in department:
                        if "校友会" in department and "校友会" not in dept_kw:
                            continue
                        bonus += dept_bonus
                        rules.append(f"+{dept_bonus:g} 重点单位:{dept_kw}")
                        break
            return L1Result(
                passed=True,
                score_bonus=bonus,
                reason=f"L1自定义关注词豁免放行: {hit_label}",
                matched_rules=rules,
            )

        # 1. 发文单位黑名单硬拦截
        if department:
            for blocked_dept in self.department_blacklist:
                if blocked_dept in department:
                    return L1Result(
                        passed=False,
                        score_bonus=0.0,
                        reason=f"L1黑名单单位拦截: {blocked_dept}",
                        matched_rules=[f"BLOCK 单位:{blocked_dept}"],
                    )

        # 2. 标题强后勤/琐事硬拦截（排除含核心豁免词的条目）
        has_exception = any(exc in title for exc in self.hard_block_exceptions)
        if not has_exception and title:
            for blocked_kw in self.title_hard_blacklist:
                if blocked_kw in title:
                    return L1Result(
                        passed=False,
                        score_bonus=0.0,
                        reason=f"L1硬拦截标题词: {blocked_kw}",
                        matched_rules=[f"BLOCK 标题:{blocked_kw}"],
                    )

        # 3. 重点发文单位基础加分（只取最匹配的一个高优先级单位，避免重复叠加）
        # 校友会/公众号同时包含重要资助与日常联谊，不继承学院正式办公单位的默认加分
        score_bonus = 0.0
        matched_rules: list[str] = []
        if department:
            for dept_kw, bonus in self.department_whitelist_bonus:
                if dept_kw in department:
                    if "校友会" in department and "校友会" not in dept_kw:
                        continue
                    score_bonus = bonus
                    matched_rules.append(f"+{bonus:g} 重点单位:{dept_kw}")
                    break

        return L1Result(
            passed=True,
            score_bonus=score_bonus,
            reason="L1通过",
            matched_rules=matched_rules,
        )
