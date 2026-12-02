"""跨平台同一通知/赛事聚合引擎（借鉴 AIHOT 聚类机制）。

功能特性：
- 检索最近 45 天活跃的 `EventGroup`；
- 提取核心赛事/奖助/教务实体锚点与字符 N-gram 重合度进行跨信源匹配，
  在模糊灰区支持调用 DeepSeek (`cluster_check.md`) 复核；
- 自动将研创网国赛通知、公文通校级转发、土木学院院内选拔/初审归入同一 `EventGroup`；
- 动态聚合各信源 `deadlines`（带 `[土木学院]`/`[校公文通]`/`[研创网]`/`[公众号]` 来源前缀），
  取最高优先级（`P0 > P1 > P2`），并以最早到期的截止时间作为主 `earliest_deadline`。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config_loader import AppConfig
from app.db.models import (
    PRIORITY_RANK,
    SOURCE_PREFIX_MAP,
    CuratedNotice,
    EventGroup,
    RawNotice,
    utcnow,
)
from app.db.session import DatabaseManager, parse_datetime_soft
from app.pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)

# 核心高辨识度实体锚点（命中同一锚点且年份兼容即可高置信归并）
CANONICAL_ENTITY_ANCHORS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("智慧城市技术与创意设计大赛", ("智慧城市技术与创意设计大赛", "研究生智慧城市", "智慧城市大赛")),
    ("全国大学生结构设计竞赛", ("全国大学生结构设计竞赛", "大学生结构设计竞赛", "结构设计竞赛")),
    ("中国研究生数学建模竞赛", ("中国研究生数学建模竞赛", "研究生数学建模竞赛", "研究生数学建模")),
    ("中国研究生人工智能创新大赛", ("中国研究生人工智能创新大赛", "研究生人工智能创新大赛")),
    ("中国研究生能源装备创新设计大赛", ("能源装备创新设计大赛", "研究生能源装备")),
    ("中国研究生机器人创新设计大赛", ("机器人创新设计大赛", "研究生机器人")),
    ("正中关爱助学金", ("正中关爱助学金", "正中关爱")),
    ("荔园挑战创新创业大赛", ("荔园挑战",)),
    ("挑战杯全国大学生课外学术科技作品竞赛", ("挑战杯",)),
    ("中国国际大学生创新大赛", ("国际大学生创新大赛", "互联网+大学生创新创业大赛")),
    ("金种子创新创业项目", ("金种子",)),
    ("国家励志奖学金", ("国家励志奖学金",)),
    ("腾讯创始人创新奖学金", ("腾讯创始人创新奖学金",)),
    ("大学生创新创业训练计划", ("大学生创新创业训练", "大创项目", "大创")),
    ("本科生推荐免试攻读研究生", ("推荐免试攻读研究生", "推荐免试", "推免资格")),
)

YEAR_RE = re.compile(r"(20\d{2})")
EDITION_RE = re.compile(r"(第[一二三四五六七八九十百千万\d]+届)")
BOILERPLATE_RE = re.compile(
    r"(关于|举办|开展|做好|转发|深圳大学|深大|土木与交通工程学院|土木学院|研究生院|教务部|学生部|校团委|校友会|基金会"
    r"|第[一二三四五六七八九十百千万\d]+届|20\d{2}年?度?|20\d{2}-20\d{2}学年|20\d{2}届"
    r"|院内|校内|初审|选拔赛|选拔|复赛|初赛|决赛|作品征集|征集|参赛|报名启动|报名|申报|评选|申请|工作安排|工作|安排|指南|盖章|审核|资格认定|立项|的通知|通知)"
)
PUNCT_RE = re.compile(r"[\s《》〈〉【】\[\]()（）|｜：:、,，.。!！?？\"'“”‘’\-—_]+")


@dataclass
class EventSignature:
    """事件核心特征签名。"""

    raw_title: str
    core_text: str
    years: set[str]
    editions: set[str]
    anchors: set[str]
    ngrams: set[str]


@dataclass
class ClusterBatchResult:
    """单次聚类统计结果。"""

    processed: int = 0
    created_groups: int = 0
    merged_into_existing: int = 0
    llm_verified: int = 0


def extract_event_signature(
    title: str,
    *,
    earliest_deadline: datetime | None = None,
    extra_text: str = "",
) -> EventSignature:
    """剥离套话前缀/后缀与届次，提取事件核心实体锚点、年份、届次及字符 2-gram。"""
    raw = (title or "").strip()
    years = set(YEAR_RE.findall(raw))
    if not years and earliest_deadline is not None:
        years.add(str(earliest_deadline.year))
    if not years and extra_text:
        years.update(YEAR_RE.findall(extra_text))

    editions = set(EDITION_RE.findall(raw))

    anchors: set[str] = set()
    for canonical, aliases in CANONICAL_ENTITY_ANCHORS:
        if any(alias in raw for alias in aliases):
            anchors.add(canonical)

    stripped = BOILERPLATE_RE.sub("", raw)
    core = PUNCT_RE.sub("", stripped).lower()
    if len(core) < 3:
        core = PUNCT_RE.sub("", raw).lower()

    ngrams = {core[i : i + 2] for i in range(max(0, len(core) - 1))} if len(core) >= 2 else ({core} if core else set())
    return EventSignature(
        raw_title=raw,
        core_text=core,
        years=years,
        editions=editions,
        anchors=anchors,
        ngrams=ngrams,
    )


def compute_event_similarity(sig_a: EventSignature, sig_b: EventSignature) -> float:
    """计算两条通知的同事件相似度（0.0 ~ 1.0）。"""
    # 若两者均明确包含年份且完全无交集（如 2025 vs 2026），严禁合并
    if sig_a.years and sig_b.years and sig_a.years.isdisjoint(sig_b.years):
        return 0.0
    # 若两者均明确包含届次且不同（如 第十一届 vs 第十二届），严禁合并
    if sig_a.editions and sig_b.editions and sig_a.editions.isdisjoint(sig_b.editions):
        return 0.0

    # 若命中同一高辨识度核心实体锚点（如“智慧城市大赛”、“正中关爱助学金”）
    if sig_a.anchors and sig_b.anchors and not sig_a.anchors.isdisjoint(sig_b.anchors):
        return 0.95

    if not sig_a.ngrams or not sig_b.ngrams:
        return 0.0

    inter = len(sig_a.ngrams & sig_b.ngrams)
    union = len(sig_a.ngrams | sig_b.ngrams)
    jaccard = inter / union if union else 0.0
    overlap = inter / min(len(sig_a.ngrams), len(sig_b.ngrams))

    # 兼顾长短标题包含关系（如国赛标题 vs 院内简写转发标题）
    return round(0.55 * jaccard + 0.45 * overlap, 4)


def _prefix_deadline_label(label: str, source_id: str) -> str:
    prefix = SOURCE_PREFIX_MAP.get(source_id, source_id)
    cleaned = (label or "截止时间").strip()
    if cleaned.startswith(f"[{prefix}]"):
        return cleaned
    if re.match(r"^\[[^\]]+\]", cleaned):
        return cleaned
    return f"[{prefix}] {cleaned}"


def _pick_canonical_title(members: list[tuple[CuratedNotice, RawNotice]]) -> str:
    """优先选择清晰规范的官方/国家级或最短完整标题作为事件组主标题。"""
    source_weight = {"cpipc": 0, "szu_board": 1, "szu_ce": 2, "wechat_rss": 3}
    ranked = sorted(
        members,
        key=lambda pair: (
            source_weight.get(pair[1].source_id, 9),
            len(pair[0].title),
        ),
    )
    return ranked[0][0].title


def refresh_event_group(db: Session, group: EventGroup) -> EventGroup:
    """根据组内所有 CuratedNotice 重新聚合优先级、多源截止时间与最早截止节点。"""
    rows = db.execute(
        select(CuratedNotice, RawNotice)
        .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
        .where(CuratedNotice.event_group_id == group.id)
        .where(CuratedNotice.is_important.is_(True))
        .order_by(CuratedNotice.id.asc())
    ).all()

    if not rows:
        return group

    members: list[tuple[CuratedNotice, RawNotice]] = [(c, r) for c, r in rows]

    # 1. 取最高优先级（P0 > P1 > P2）
    best_priority = min(
        (c.priority for c, _ in members),
        key=lambda p: PRIORITY_RANK.get(p, 9),
    )
    group.priority = best_priority
    group.category = members[0][0].category
    group.canonical_title = _pick_canonical_title(members)

    # 2. 动态聚合多源 deadlines（附加来源前缀，按时间升序排序并去重）
    merged_deadlines: list[tuple[datetime, dict[str, Any]]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for curated, raw in members:
        for dl in curated.deadlines:
            if not isinstance(dl, dict):
                continue
            dt_str = str(dl.get("datetime") or "").strip()
            dt_obj = parse_datetime_soft(dt_str)
            if dt_obj is None:
                continue
            labeled = _prefix_deadline_label(str(dl.get("label") or "截止时间"), raw.source_id)
            dedup_key = (raw.source_id, labeled, dt_str)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            merged_deadlines.append(
                (
                    dt_obj,
                    {
                        "label": labeled,
                        "datetime": dt_str,
                        "source_id": raw.source_id,
                        "source_label": SOURCE_PREFIX_MAP.get(raw.source_id, raw.source_id),
                        "notice_id": curated.id,
                    },
                )
            )

    merged_deadlines.sort(key=lambda pair: pair[0])
    group.deadlines_json = json.dumps(
        [entry for _, entry in merged_deadlines], ensure_ascii=False
    )
    if merged_deadlines:
        group.earliest_deadline = merged_deadlines[0][0]
    else:
        non_null_dts = [c.earliest_deadline for c, _ in members if c.earliest_deadline is not None]
        group.earliest_deadline = min(non_null_dts) if non_null_dts else None

    # 2.5 聚合事件最早开始时间
    non_null_starts = [
        (c.custom_start_at or c.start_at)
        for c, _ in members
        if (c.custom_start_at or c.start_at) is not None
    ]
    if non_null_starts:
        earliest_start = min(non_null_starts)
        group.start_at = earliest_start
        group.start_at_text = earliest_start.strftime("%Y-%m-%d %H:%M")
    else:
        group.start_at = None
        group.start_at_text = None

    # 3. 合成跨平台摘要
    sources_present = []
    for _, raw in members:
        label = SOURCE_PREFIX_MAP.get(raw.source_id, raw.source_id)
        if label not in sources_present:
            sources_present.append(label)
    lead_summary = members[0][0].summary or members[0][0].title
    if len(sources_present) > 1:
        group.summary = f"已聚合 {' + '.join(sources_present)} 共 {len(members)} 条关联通知。{lead_summary}"
    else:
        group.summary = lead_summary

    group.updated_at = utcnow()
    db.flush()
    return group


class EventClusterer:
    """跨平台同一通知/赛事聚合器。"""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseManager,
        llm_client: LLMClient | None = None,
        *,
        window_days: int = 45,
        high_threshold: float = 0.55,
        gray_threshold: float = 0.28,
        use_llm_check: bool = True,
    ) -> None:
        self.config = config
        self.db = db
        self.llm_client = llm_client or LLMClient(config.llm)
        self.window_days = window_days
        self.high_threshold = high_threshold
        self.gray_threshold = gray_threshold
        self.use_llm_check = use_llm_check
        self._cluster_prompt: str | None = None

    def _get_cluster_prompt(self) -> str:
        if self._cluster_prompt is None:
            self._cluster_prompt = self.config.load_prompt("cluster_check", render_profile=True)
        return self._cluster_prompt

    def _llm_verify_same_event(
        self, notice: CuratedNotice, group: EventGroup
    ) -> tuple[bool, str | None]:
        if not (self.use_llm_check and self.llm_client.is_configured):
            return False, None
        user_prompt = (
            f"【新通知】\n标题：{notice.title}\n分类：{notice.category}\n摘要：{notice.summary}\n\n"
            f"【已有事件组】\n主标题：{group.canonical_title}\n分类：{group.category}\n摘要：{group.summary or ''}"
        )
        resp = self.llm_client.chat_json(self._get_cluster_prompt(), user_prompt)
        if not resp.ok or resp.data is None:
            return False, None
        same = bool(resp.data.get("same_event", False))
        canonical = str(resp.data.get("canonical_title") or "").strip() or None
        return same, canonical

    def cluster_unassigned(
        self, curated_ids: list[int] | None = None
    ) -> ClusterBatchResult:
        """为未分组的重要 CuratedNotice 归并或新建 EventGroup。"""
        result = ClusterBatchResult()
        cutoff = utcnow() - timedelta(days=self.window_days)

        with self.db.session() as db:
            stmt = (
                select(CuratedNotice)
                .where(CuratedNotice.is_important.is_(True))
                .where(CuratedNotice.event_group_id.is_(None))
                .order_by(CuratedNotice.id.asc())
            )
            if curated_ids is not None:
                if not curated_ids:
                    return result
                stmt = stmt.where(CuratedNotice.id.in_(curated_ids))

            unassigned = list(db.scalars(stmt).all())
            if not unassigned:
                return result

            active_groups: list[EventGroup] = list(
                db.scalars(
                    select(EventGroup)
                    .where(EventGroup.status == "active")
                    .where(EventGroup.updated_at >= cutoff)
                    .order_by(EventGroup.updated_at.desc())
                ).all()
            )
            group_sigs: dict[int, EventSignature] = {
                g.id: extract_event_signature(
                    g.canonical_title, earliest_deadline=g.earliest_deadline
                )
                for g in active_groups
            }

            for notice in unassigned:
                result.processed += 1
                sig = extract_event_signature(
                    notice.title, earliest_deadline=notice.earliest_deadline
                )

                best_group: EventGroup | None = None
                best_score = 0.0
                for grp in active_groups:
                    score = compute_event_similarity(sig, group_sigs[grp.id])
                    if score > best_score:
                        best_score = score
                        best_group = grp

                matched_group: EventGroup | None = None
                if best_group is not None and best_score >= self.high_threshold:
                    matched_group = best_group
                elif (
                    best_group is not None
                    and best_score >= self.gray_threshold
                    and self.use_llm_check
                    and self.llm_client.is_configured
                ):
                    result.llm_verified += 1
                    is_same, suggested_title = self._llm_verify_same_event(
                        notice, best_group
                    )
                    if is_same:
                        matched_group = best_group
                        if suggested_title:
                            matched_group.canonical_title = suggested_title

                if matched_group is not None:
                    notice.event_group_id = matched_group.id
                    db.flush()
                    refresh_event_group(db, matched_group)
                    group_sigs[matched_group.id] = extract_event_signature(
                        matched_group.canonical_title,
                        earliest_deadline=matched_group.earliest_deadline,
                    )
                    result.merged_into_existing += 1
                else:
                    new_group = EventGroup(
                        canonical_title=notice.title,
                        category=notice.category,
                        priority=notice.priority,
                        earliest_deadline=notice.earliest_deadline,
                        deadlines_json="[]",
                        summary=notice.summary,
                        status="active",
                    )
                    db.add(new_group)
                    db.flush()
                    notice.event_group_id = new_group.id
                    db.flush()
                    refresh_event_group(db, new_group)
                    active_groups.insert(0, new_group)
                    group_sigs[new_group.id] = extract_event_signature(
                        new_group.canonical_title,
                        earliest_deadline=new_group.earliest_deadline,
                    )
                    result.created_groups += 1

        return result
