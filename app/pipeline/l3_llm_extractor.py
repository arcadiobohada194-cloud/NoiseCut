"""L3 语义精筛与结构化抽取引擎（DeepSeek + 无 Key 本地启发式回退双模式）。

功能特性：
- DeepSeek 模式（已配置 API Key 时）：消费 `pending_l3` 原始通知，结合 `config/profile.yaml`
  与通知发布日期调用 `LLMClient`（JSON Mode），识别外院无关专业/赛后回顾并写入 `filtered_l3`，
  或生成包含 `priority`/`category`/`deadlines`/`evidence_quote` 的 `CuratedNotice`。
- 防幻觉兜底：若模型未返回或篡改 `evidence_quote`，自动使用本地正则从原文摘录真实关键句。
- 本地启发式回退模式（无 Key 且未显式 `--skip-llm` 时）：使用本地规则与中文日期正则产出
  `llm_model="rule-fallback"` 的结构化结果，支持后续配置 Key 后通过 `--reprocess-fallback`
  一键升级为 DeepSeek 精筛。
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.config_loader import AppConfig
from app.db.models import CuratedNotice, EventGroup, RawNotice, utcnow
from app.db.session import DatabaseManager, parse_datetime_soft
from app.pipeline.grade_profile import (
    build_custom_keywords_prompt_context,
    build_grade_prompt_context,
    build_major_prompt_context,
    get_preferences_path,
    load_preferences,
)
from app.pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)

VALID_PRIORITIES = ("P0", "P1", "P2")
VALID_CATEGORIES = ("奖助评优", "招聘就业", "学科竞赛", "教务科研", "国际交流", "其他重要")
FALLBACK_MODEL_NAME = "rule-fallback"

# 常见明确限定外院/非本院受众的表达（无 Key 回退模式用于拦截）
EXCLUDED_AUDIENCE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("仅限医学部/临床医学", re.compile(r"(仅限|限|面向).{0,8}(医学部|临床医学|护理学|口腔医学|药学)")),
    ("仅限艺术学部", re.compile(r"(仅限|限).{0,6}(艺术学部|音乐舞蹈|美术与设计|戏剧影视)")),
    ("仅限法学院/外国语学院", re.compile(r"(仅限|限).{0,6}(法学院|外国语学院|人文学院|传播学院)")),
    ("仅限教职工/离退休", re.compile(r"(仅限|面向全校).{0,4}(教职工|工会会员|离退休)")),
]

OWN_AUDIENCE_GUARD_RE = re.compile(r"土木|交通|建工|智能建造|工程管理|全校学生|全校本科生|全校研究生|各学院")

# 截止时间抽取正则（覆盖 2026年4月15日17:00、2026-04-15 17:00、4月15日 等）
DEADLINE_CLAUSE_RE = re.compile(
    r"(?P<label>(?:院内初审|学院审核|学院初审|学院材料提交|校内选拔|作品提交|系统填报|网上报名|报名|申报|提交材料|材料提交|提交|缴费|初赛|复赛|决赛|答辩|开题|盲审|评审|选课|申请)?(?:截止时间|截止日期|截止|截至|时间|日期)?)"
    r"[^。\n；;]{0,16}?"
    r"(?P<date>(?:20\d{2}\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?(?:\s*(?:上午|下午|晚上)?\s*\d{1,2}[:：]\d{2})?)"
    r"(?P<suffix>\s*(?:前|之前|止|截止))?",
)

EXPLICIT_DT_RE = re.compile(
    r"(?:(?P<year>20\d{2})\s*[年/.-]\s*)?"
    r"(?P<month>\d{1,2})\s*[月/.-]\s*(?P<day>\d{1,2})\s*日?"
    r"(?:\s*(?P<period>上午|下午|晚上)?\s*(?P<hour>\d{1,2})\s*[:：]\s*(?P<minute>\d{2}))?"
)

EVIDENCE_CUE_RE = re.compile(
    r"(截止|截至|前提交|前完成|前将|前交|前报|报名时间|申报时间|举办时间|宣讲时间|报名方式|资助|元/人|万元|推免|盲审|答辩|选拔|双选会|招聘会|宣讲会|面向|申请表|报名表|交至|附件\d)"
)

# 同日时间区间，如 2026年11月28日14:00-17:30 / 11月28日下午14:00至17:30
SAME_DAY_TIME_RANGE_RE = re.compile(
    r"(?P<date>(?:20\d{2}\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?)"
    r"\s*(?P<period>上午|下午|晚上)?\s*"
    r"(?P<sh>\d{1,2})\s*[:：]\s*(?P<sm>\d{2})\s*(?:[-~～至到—]+)\s*"
    r"(?P<eh>\d{1,2})\s*[:：]\s*(?P<em>\d{2})"
)

# 跨日日期区间，如 2026年11月25日至12月5日 / 11月25日—12月5日17:00
DATE_RANGE_RE = re.compile(
    r"(?P<start>(?:20\d{2}\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?(?:\s*\d{1,2}[:：]\d{2})?)"
    r"\s*(?:至|到|—|~|～|-)\s*"
    r"(?P<end>(?:20\d{2}\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?(?:\s*\d{1,2}[:：]\d{2})?)"
)

# 即日起至某日
FROM_NOW_RANGE_RE = re.compile(
    r"(?:即日起|自通知发布之日起|自本通知发布之日起)\s*(?:至|到)\s*"
    r"(?P<end>(?:20\d{2}\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?(?:\s*\d{1,2}[:：]\d{2})?)"
)

# 显式开始/举办时间
EXPLICIT_START_RE = re.compile(
    r"(?:开始时间|开放时间|开放申报时间|报名开始|申报开始|举办时间|宣讲时间|活动时间|时间)\s*[:：为]?\s*"
    r"(?P<start>(?:20\d{2}\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?(?:\s*(?:上午|下午|晚上)?\s*\d{1,2}[:：]\d{2})?)"
)


@dataclass
class L3BatchResult:
    """单次 L3 批量精筛统计指标。"""

    mode: str = "skipped"  # deepseek / rule-fallback / skipped
    total_candidates: int = 0
    curated_count: int = 0
    filtered_l3_count: int = 0
    upgraded_fallback_count: int = 0
    error_count: int = 0
    curated_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def normalize_deadline_datetime(
    raw_value: str, ref_dt: datetime | None = None
) -> tuple[str, datetime | None]:
    """将日期时间文本归一化为 `YYYY-MM-DD HH:MM` 及对应 datetime。"""
    text = (raw_value or "").strip()
    if not text:
        return "", None

    match = EXPLICIT_DT_RE.search(text)
    if not match:
        parsed = parse_datetime_soft(text)
        if parsed is None:
            return "", None
        if parsed.hour == 0 and parsed.minute == 0 and ":" not in text and "：" not in text:
            parsed = parsed.replace(hour=23, minute=59)
        return parsed.strftime("%Y-%m-%d %H:%M"), parsed

    base_ref = ref_dt or utcnow()
    year_str = match.group("year")
    month = int(match.group("month"))
    day = int(match.group("day"))

    if not (1 <= month <= 12 and 1 <= day <= 31):
        return "", None

    if year_str:
        year = int(year_str)
    else:
        year = base_ref.year
        # 若跨年通知（如 11-12 月发布次年 1-3 月截止），自动顺延至下一年
        if month < base_ref.month and (base_ref.month - month) >= 6:
            year += 1

    hour_str = match.group("hour")
    minute_str = match.group("minute")
    period = match.group("period") or ""
    if hour_str is not None and minute_str is not None:
        hour = int(hour_str)
        minute = int(minute_str)
        if period in ("下午", "晚上") and 1 <= hour <= 11:
            hour += 12
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            hour, minute = 23, 59
    else:
        hour, minute = 23, 59

    try:
        dt = datetime(year, month, day, hour, minute)
    except ValueError:
        return "", None
    return dt.strftime("%Y-%m-%d %H:%M"), dt


def _clean_deadline_label(raw_label: str, clause: str) -> str:
    label = re.sub(r"[\s:：,，、()（）【】\[\]]+", "", raw_label or "")
    for candidate, keyword in (
        ("院内初审截止", "院内初审"),
        ("学院材料提交截止", "学院材料"),
        ("学院审核截止", "学院审核"),
        ("校内选拔截止", "校内选拔"),
        ("作品提交截止", "作品提交"),
        ("系统填报截止", "系统填报"),
        ("缴费截止", "缴费"),
        ("盲审提交截止", "盲审"),
        ("开题时间", "开题"),
        ("答辩时间", "答辩"),
        ("选课时间", "选课"),
        ("申报截止", "申报"),
        ("报名截止", "报名"),
        ("材料提交截止", "提交"),
    ):
        if keyword in clause:
            return candidate
    if label and len(label) <= 16:
        return label if label.endswith(("截止", "时间", "日期")) else f"{label}截止"
    return "关键截止时间"


def extract_deadlines_heuristic(
    text: str, ref_dt: datetime | None = None
) -> list[dict[str, str]]:
    """使用中文日期与时间线索正则，从通知文本中抽取并归一化多阶段截止时间。"""
    if not text:
        return []

    results: list[tuple[datetime, dict[str, str]]] = []
    seen_dt_keys: set[str] = set()

    # 按句切分，避免跨句误拼接标签与日期
    clauses = re.split(r"[。！？!\n；;]+", text)
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        # 仅在含时间行动线索的句子里抽取，避免把通知落款发布日期当成截止日期
        has_action_cue = bool(
            re.search(
                r"(截止|截至|前|之前|报名|申报|提交|初审|选拔|答辩|开题|盲审|缴费|选课|申请|评审|时间|日期)",
                clause,
            )
        )
        if not has_action_cue:
            continue
        # 跳过纯“发布时间：2026-03-10”元信息行
        if re.match(r"^(发布时间|发布日期|更新日期|日期)\s*[:：]", clause):
            continue

        for match in DEADLINE_CLAUSE_RE.finditer(clause):
            date_str = match.group("date")
            norm_str, dt_obj = normalize_deadline_datetime(date_str, ref_dt=ref_dt)
            if not norm_str or dt_obj is None:
                continue
            # 若仅有年月日在句子里且无截止/前/报名等语境，忽略早于发布日期超过 30 天的历史年份日期
            if ref_dt is not None and dt_obj < (ref_dt - timedelta(days=30)):
                continue
            if norm_str in seen_dt_keys:
                continue
            seen_dt_keys.add(norm_str)
            label = _clean_deadline_label(match.group("label") or "", clause)
            results.append((dt_obj, {"label": label, "datetime": norm_str}))

    results.sort(key=lambda item: item[0])
    return [entry for _, entry in results]


def extract_evidence_quote(text: str, title: str = "") -> str:
    """从原文中逐字摘录 1~2 句最关键的证据原句，杜绝幻觉。"""
    combined = (text or "").strip()
    if not combined:
        return (title or "").strip()[:160]

    sentences = [
        re.sub(r"\s+", " ", seg).strip()
        for seg in re.split(r"(?<=[。！？!；;])|\n+", combined)
        if seg and seg.strip()
    ]
    if not sentences:
        return (title or combined)[:160]

    scored: list[tuple[int, int, str]] = []
    for idx, sent in enumerate(sentences):
        if len(sent) < 8:
            continue
        score = 0
        if EVIDENCE_CUE_RE.search(sent):
            score += 3
        if EXPLICIT_DT_RE.search(sent):
            score += 4
        if re.search(r"土木|研究生|本科生|全校|学院|同学", sent):
            score += 1
        if 15 <= len(sent) <= 150:
            score += 1
        scored.append((score, -idx, sent))

    if not scored:
        return sentences[0][:160]

    scored.sort(reverse=True)
    best = scored[0][2]
    return best[:180]


def verify_or_repair_evidence_quote(
    quote: str | None, source_text: str, title: str
) -> str:
    """校验模型输出的 evidence_quote 是否来自原文，若空或明显失真则用原文真实句兜底。"""
    cleaned = re.sub(r"\s+", " ", (quote or "")).strip()
    corpus = re.sub(r"\s+", " ", f"{title}\n{source_text}")
    if cleaned and len(cleaned) >= 6:
        # 直接子串匹配，或去除中英文标点空格后匹配
        if cleaned in corpus:
            return cleaned[:220]
        compact_quote = re.sub(r"[\s,，。；;：:！!？?\"'“”‘’]", "", cleaned)
        compact_corpus = re.sub(r"[\s,，。；;：:！!？?\"'“”‘’]", "", corpus)
        if compact_quote and compact_quote in compact_corpus:
            return cleaned[:220]
    return extract_evidence_quote(source_text, title=title)


def check_excluded_audience_heuristic(title: str, content: str) -> str | None:
    """本地回退模式下识别明确限定外院无关专业的通知。"""
    text = f"{title}\n{content[:1200]}"
    if OWN_AUDIENCE_GUARD_RE.search(text):
        return None
    for label, pattern in EXCLUDED_AUDIENCE_PATTERNS:
        if pattern.search(text):
            return f"受众不匹配（{label}）"
    return None


def extract_start_and_end_heuristic(
    text: str, ref_dt: datetime | None = None
) -> tuple[str, datetime | None, list[dict[str, str]]]:
    """抽取事件的开始日期时间 (start_at_text, start_at_dt) 及区间关联的截止/结束节点。"""
    if not text:
        return "", None, []

    base_ref = ref_dt or utcnow()
    extra_deadlines: list[dict[str, str]] = []

    # 1. 同日精确起止时间（如招聘会/宣讲会 11月28日 14:00-17:30）
    m_same = SAME_DAY_TIME_RANGE_RE.search(text)
    if m_same:
        date_part = m_same.group("date")
        period = m_same.group("period") or ""
        sh, sm = int(m_same.group("sh")), int(m_same.group("sm"))
        eh, em = int(m_same.group("eh")), int(m_same.group("em"))
        if period in ("下午", "晚上") and 1 <= sh <= 11:
            sh += 12
        if period in ("下午", "晚上") and 1 <= eh <= 11:
            eh += 12
        s_str, s_dt = normalize_deadline_datetime(f"{date_part} {sh:02d}:{sm:02d}", ref_dt=base_ref)
        e_str, e_dt = normalize_deadline_datetime(f"{date_part} {eh:02d}:{em:02d}", ref_dt=base_ref)
        if s_dt and e_dt:
            label = "招聘会/宣讲会结束" if re.search(r"招聘|双选|宣讲", text) else "活动结束时间"
            extra_deadlines.append({"label": label, "datetime": e_str})
            return s_str, s_dt, extra_deadlines

    # 2. 跨日日期区间（如 11月25日至12月5日）
    m_range = DATE_RANGE_RE.search(text)
    if m_range:
        raw_s = m_range.group("start")
        raw_e = m_range.group("end")
        s_str, s_dt = normalize_deadline_datetime(raw_s, ref_dt=base_ref)
        if s_dt and ":" not in raw_s and "：" not in raw_s:
            s_dt = s_dt.replace(hour=9, minute=0)
            s_str = s_dt.strftime("%Y-%m-%d %H:%M")
        e_str, e_dt = normalize_deadline_datetime(raw_e, ref_dt=s_dt or base_ref)
        if s_dt and e_dt and e_dt >= s_dt:
            extra_deadlines.append({"label": "申报/活动截止", "datetime": e_str})
            return s_str, s_dt, extra_deadlines

    # 3. 即日起至某日
    m_now = FROM_NOW_RANGE_RE.search(text)
    if m_now:
        s_dt = base_ref.replace(hour=9, minute=0, second=0, microsecond=0)
        s_str = s_dt.strftime("%Y-%m-%d %H:%M")
        e_str, e_dt = normalize_deadline_datetime(m_now.group("end"), ref_dt=base_ref)
        if e_dt:
            extra_deadlines.append({"label": "截止时间", "datetime": e_str})
        return s_str, s_dt, extra_deadlines

    # 4. 显式开始/举办时间
    m_start = EXPLICIT_START_RE.search(text)
    if m_start:
        raw_s = m_start.group("start")
        s_str, s_dt = normalize_deadline_datetime(raw_s, ref_dt=base_ref)
        if s_dt and ":" not in raw_s and "：" not in raw_s:
            s_dt = s_dt.replace(hour=9, minute=0)
            s_str = s_dt.strftime("%Y-%m-%d %H:%M")
        return s_str, s_dt, extra_deadlines

    return "", None, []


def infer_category_heuristic(text: str) -> str:
    """基于关键词推断 6 类标准分类（突出奖助评优、招聘就业、学科竞赛三大核心）。"""
    if re.search(r"招聘会|双选会|宣讲会|校园招聘|专场招聘|秋招|春招|校招|选调生|供需见面会|人才引进|实习生招募|暑期实习", text):
        return "招聘就业"
    if re.search(r"奖学金|助学金|正中关爱|评优|评奖|资助|补贴|补助|勤工助学|励志|国奖", text):
        return "奖助评优"
    if re.search(r"竞赛|大赛|金种子|挑战杯|荔园挑战|大创|创新创业|结构设计|智慧城市|数学建模|BIM|CIM|研创网", text):
        return "学科竞赛"
    if re.search(r"国际交流|海外高校|交换生|访学|留学|出境|境外交流", text):
        return "国际交流"
    if re.search(r"推免|推荐免试|保研|选课|缓考|重修|转专业|学分|学位论文|盲审|开题|答辩|中期考核|毕业论文|培养方案", text):
        return "教务科研"
    return "其他重要"


def infer_priority_heuristic(
    text: str,
    l2_score: float,
    earliest_deadline: datetime | None,
    ref_dt: datetime | None = None,
) -> str:
    """结合紧急截止时间、高价值主题词与 L2 得分推断 P0 / P1 / P2。"""
    now_ref = ref_dt or utcnow()
    if earliest_deadline is not None:
        days_left = (earliest_deadline - now_ref).total_seconds() / 86400.0
        if 0 <= days_left <= 7:
            return "P0"

    if re.search(
        r"助学金|奖学金|双选会|招聘会|专场宣讲会|选调生|推免|推荐免试|保研|盲审|答辩|选课|缓考|结构设计竞赛|金种子|荔园挑战|挑战杯|智慧城市|数学建模",
        text,
    ):
        return "P0"

    if l2_score >= 60:
        return "P0"
    if l2_score >= 25 or re.search(r"竞赛|大赛|大创|访学|交换生|专场招聘|宣讲会|实习", text):
        return "P1"
    return "P2"


def compute_earliest_deadline(
    deadlines: list[dict[str, Any]], ref_dt: datetime | None = None
) -> tuple[list[dict[str, str]], datetime | None]:
    """清洗并排序多阶段 deadlines，同时返回最早截止时间 datetime。"""
    normalized: list[tuple[datetime, dict[str, str]]] = []
    seen: set[tuple[str, str]] = set()
    for item in deadlines or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "截止时间").strip() or "截止时间"
        raw_dt = str(item.get("datetime") or item.get("time") or "").strip()
        norm_str, dt_obj = normalize_deadline_datetime(raw_dt, ref_dt=ref_dt)
        if not norm_str or dt_obj is None:
            continue
        key = (label, norm_str)
        if key in seen:
            continue
        seen.add(key)
        normalized.append((dt_obj, {"label": label, "datetime": norm_str}))

    normalized.sort(key=lambda pair: pair[0])
    earliest = normalized[0][0] if normalized else None
    return [entry for _, entry in normalized], earliest


class L3Extractor:
    """L3 DeepSeek 结构化精筛 + 无 Key 本地启发式回退引擎。"""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseManager,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.llm_client = llm_client or LLMClient(config.llm)

    def _get_system_prompt(self) -> str:
        prefs = load_preferences(get_preferences_path(self.config.project_root))
        grade_ctx = build_grade_prompt_context(prefs.grade)
        major_ctx = build_major_prompt_context(prefs.major)
        kw_ctx = build_custom_keywords_prompt_context(prefs.custom_keywords)
        return self.config.load_prompt(
            "l3_extract",
            render_profile=True,
            grade_context=grade_ctx,
            major_context=major_ctx,
            custom_keywords_context=kw_ctx,
        )

    def _build_user_prompt(self, raw: RawNotice) -> str:
        attachments = raw.attachments
        att_lines = (
            "\n".join(f"- {att.get('name', '附件')}: {att.get('url', '')}" for att in attachments)
            if attachments
            else "无"
        )
        body = (raw.content_text or raw.summary_snippet or "").strip()
        if len(body) > 4000:
            body = body[:4000] + "\n...（正文已截断）"

        return (
            f"来源信源：{raw.source_id}\n"
            f"栏目：{raw.channel or '未分类'}\n"
            f"发文单位：{raw.department or '未知'}\n"
            f"发布日期：{raw.published_at or '未知'}\n"
            f"原始标题：{raw.title}\n"
            f"原文链接：{raw.url}\n"
            f"L2命中规则：{', '.join(raw.l2_hits) if raw.l2_hits else '无'}\n"
            f"附件列表：\n{att_lines}\n\n"
            f"正文内容：\n{body or '（无正文，仅凭标题与元数据判断）'}"
        )

    def _run_fallback_on_raw(self, raw: RawNotice) -> tuple[bool, str | None, dict[str, Any]]:
        """无 API Key 时的本地规则 + 正则启发式精筛。"""
        body = (raw.content_text or raw.summary_snippet or "").strip()
        combined = f"{raw.title}\n{raw.channel or ''}\n{raw.department or ''}\n{body}"

        exclude_reason = check_excluded_audience_heuristic(raw.title, body)
        if exclude_reason:
            return False, exclude_reason, {}

        ref_dt = raw.published_dt or parse_datetime_soft(raw.published_at) or utcnow()
        start_text, start_dt, range_dls = extract_start_and_end_heuristic(
            f"{raw.title}\n{body}", ref_dt=ref_dt
        )
        deadlines = extract_deadlines_heuristic(f"{raw.title}\n{body}", ref_dt=ref_dt)
        deadlines, earliest = compute_earliest_deadline(
            [*range_dls, *deadlines], ref_dt=ref_dt
        )
        category = infer_category_heuristic(combined)
        priority = infer_priority_heuristic(
            combined,
            l2_score=float(raw.l2_score or 0.0),
            earliest_deadline=earliest,
            ref_dt=ref_dt,
        )
        evidence = extract_evidence_quote(body, title=raw.title)

        summary_parts: list[str] = []
        if raw.department:
            summary_parts.append(f"由{raw.department}发布")
        summary_parts.append(f"属于{category}")
        if start_text:
            summary_parts.append(f"开始时间 {start_text}")
        if deadlines:
            first_dl = deadlines[0]
            summary_parts.append(f"最早节点为{first_dl['label']}（{first_dl['datetime']}）")
        if evidence and evidence != raw.title:
            summary_parts.append(f"关键说明：{evidence[:90]}")
        summary = "，".join(summary_parts) + "。"

        profile_name = str(self.config.profile.get("name", "深大土木与交通工程学院本科生/研究生"))
        payload = {
            "is_important": True,
            "priority": priority,
            "category": category,
            "title": raw.title[:120],
            "summary": summary,
            "target_audience": profile_name,
            "start_at": start_dt,
            "start_at_text": start_text or None,
            "deadlines": deadlines,
            "earliest_deadline": earliest,
            "evidence_quote": evidence,
            "llm_model": FALLBACK_MODEL_NAME,
            "llm_raw_json": None,
        }
        return True, None, payload

    def _run_deepseek_on_raw(
        self, raw: RawNotice, *, system_prompt: str | None = None
    ) -> tuple[bool | None, str | None, dict[str, Any]]:
        """调用 DeepSeek JSON Mode 精筛单条通知。返回 (is_important|None出错, reason, payload)。"""
        user_prompt = self._build_user_prompt(raw)
        sys_prompt = system_prompt if system_prompt is not None else self._get_system_prompt()
        resp = self.llm_client.chat_json(sys_prompt, user_prompt)
        if resp.skipped or not resp.ok or resp.data is None:
            return None, resp.error or resp.skip_reason or "LLM 调用失败", {}

        data = resp.data
        is_important = bool(data.get("is_important", False))
        if not is_important:
            reason = str(data.get("reject_reason") or "L3语义判定非目标重要通知").strip()
            return False, reason, {}

        raw_priority = str(data.get("priority") or "P2").strip().upper()
        priority = raw_priority if raw_priority in VALID_PRIORITIES else "P2"

        raw_category = str(data.get("category") or "其他重要").strip()
        category = raw_category if raw_category in VALID_CATEGORIES else "其他重要"

        title = str(data.get("title") or raw.title).strip()[:120] or raw.title
        summary = str(data.get("summary") or "").strip()
        target_audience = str(
            data.get("target_audience")
            or self.config.profile.get("name", "土木与交通工程学院本科生、研究生")
        ).strip()[:250]

        body = (raw.content_text or raw.summary_snippet or "").strip()
        ref_dt = raw.published_dt or parse_datetime_soft(raw.published_at) or utcnow()

        raw_start = str(data.get("start_time") or data.get("start_at") or "").strip()
        start_text, start_dt = (
            normalize_deadline_datetime(raw_start, ref_dt=ref_dt)
            if raw_start
            else ("", None)
        )
        if start_dt is None:
            fb_start_text, fb_start_dt, range_dls = extract_start_and_end_heuristic(
                f"{raw.title}\n{body}", ref_dt=ref_dt
            )
            start_text, start_dt = fb_start_text, fb_start_dt
        else:
            range_dls = []

        raw_deadlines = data.get("deadlines") if isinstance(data.get("deadlines"), list) else []
        deadlines, earliest = compute_earliest_deadline(raw_deadlines, ref_dt=ref_dt)
        if not deadlines:
            fallback_dls = extract_deadlines_heuristic(f"{raw.title}\n{body}", ref_dt=ref_dt)
            deadlines, earliest = compute_earliest_deadline(
                [*range_dls, *fallback_dls], ref_dt=ref_dt
            )

        evidence = verify_or_repair_evidence_quote(
            str(data.get("evidence_quote") or ""),
            source_text=body,
            title=raw.title,
        )
        if not summary:
            summary = evidence or title

        payload = {
            "is_important": True,
            "priority": priority,
            "category": category,
            "title": title,
            "summary": summary,
            "target_audience": target_audience,
            "start_at": start_dt,
            "start_at_text": start_text or None,
            "deadlines": deadlines,
            "earliest_deadline": earliest,
            "evidence_quote": evidence,
            "llm_model": resp.model or self.config.llm.model,
            "llm_raw_json": resp.raw_text,
        }
        return True, None, payload

    def process_pending(
        self,
        *,
        skip_llm: bool = False,
        reprocess_fallback: bool = False,
        limit: int | None = None,
        max_workers: int = 6,
    ) -> L3BatchResult:
        """批量处理 `pending_l3`（及可选重跑 `rule-fallback`）原始通知。

        当 DeepSeek 可用且待处理条数 > 1 时，自动先探针执行首条（确保 401/402 即时熔断），
        随后使用线程池并发调用 DeepSeek API 并在主线程统一落库 SQLite + 刷新受影响的 EventGroup。
        """
        from app.pipeline.cluster import refresh_event_group

        if skip_llm:
            return L3BatchResult(mode="skipped")

        use_deepseek = self.llm_client.is_configured
        mode = "deepseek" if use_deepseek else FALLBACK_MODEL_NAME
        batch_result = L3BatchResult(mode=mode)

        def _is_fatal_auth_error(err: str | None) -> bool:
            if not err:
                return False
            low = err.lower()
            return any(
                marker in low
                for marker in (
                    "401",
                    "402",
                    "authentication fails",
                    "invalid_api_key",
                    "insufficient balance",
                )
            )

        with self.db.session() as db:
            pending_stmt = (
                select(RawNotice)
                .where(RawNotice.status == "pending_l3")
                .order_by(RawNotice.id.asc())
            )
            candidates: list[RawNotice] = list(db.scalars(pending_stmt).all())

            fallback_ids: set[int] = set()
            if reprocess_fallback and use_deepseek:
                fb_stmt = (
                    select(RawNotice)
                    .join(CuratedNotice, CuratedNotice.raw_notice_id == RawNotice.id)
                    .where(CuratedNotice.llm_model == FALLBACK_MODEL_NAME)
                    .order_by(RawNotice.id.asc())
                )
                seen_ids = {c.id for c in candidates}
                for fb_raw in db.scalars(fb_stmt).all():
                    if fb_raw.id not in seen_ids:
                        candidates.append(fb_raw)
                        seen_ids.add(fb_raw.id)
                        fallback_ids.add(fb_raw.id)

            if limit is not None and limit > 0:
                candidates = candidates[:limit]

            batch_result.total_candidates = len(candidates)
            if not candidates:
                return batch_result

            # 预先在主线程计算系统提示词与决策结果映射（raw_id -> (decision, reason, payload)）
            decisions: dict[int, tuple[bool | None, str | None, dict[str, Any]]] = {}
            sys_prompt = self._get_system_prompt() if use_deepseek else ""

            if use_deepseek:
                # 1. 首条探针，若 401/402 立即熔断降级
                first_raw = candidates[0]
                d0, r0, p0 = self._run_deepseek_on_raw(first_raw, system_prompt=sys_prompt)
                if d0 is None and _is_fatal_auth_error(r0):
                    logger.warning(
                        "DeepSeek API 鉴权/额度异常，本批次立即熔断并自动降级至 rule-fallback：%s",
                        r0,
                    )
                    use_deepseek = False
                    batch_result.mode = "rule-fallback(auth-fallback)"
                    batch_result.errors.append(
                        "DeepSeek API 鉴权失败（401/无效Key或余额不足），已自动降级为本地规则精筛（修复 .env 后可运行 --reprocess-fallback 一键升级）"
                    )
                    decisions[first_raw.id] = self._run_fallback_on_raw(first_raw)
                    for raw in candidates[1:]:
                        decisions[raw.id] = self._run_fallback_on_raw(raw)
                else:
                    decisions[first_raw.id] = (d0, r0, p0)
                    rest = candidates[1:]
                    if rest:
                        workers = max(1, min(int(max_workers or 1), len(rest)))
                        if workers == 1:
                            for raw in rest:
                                decisions[raw.id] = self._run_deepseek_on_raw(
                                    raw, system_prompt=sys_prompt
                                )
                        else:
                            # 在主线程预读取 ORM 字段以保证工作线程零数据库访问
                            for raw in rest:
                                _ = (
                                    raw.id,
                                    raw.source_id,
                                    raw.channel,
                                    raw.department,
                                    raw.published_at,
                                    raw.published_dt,
                                    raw.title,
                                    raw.url,
                                    raw.content_text,
                                    raw.summary_snippet,
                                    raw.attachments_json,
                                    raw.l2_hits_json,
                                    raw.l2_score,
                                )
                            with ThreadPoolExecutor(max_workers=workers) as pool:
                                future_map = {
                                    pool.submit(
                                        self._run_deepseek_on_raw,
                                        raw,
                                        system_prompt=sys_prompt,
                                    ): raw
                                    for raw in rest
                                }
                                for fut in as_completed(future_map):
                                    raw_obj = future_map[fut]
                                    try:
                                        decisions[raw_obj.id] = fut.result()
                                    except Exception as exc:
                                        decisions[raw_obj.id] = (None, str(exc), {})
            else:
                for raw in candidates:
                    decisions[raw.id] = self._run_fallback_on_raw(raw)

            # 主线程统一安全写入 SQLite
            touched_group_ids: set[int] = set()
            for raw in candidates:
                is_fallback_upgrade = raw.id in fallback_ids
                decision, reason, payload = decisions[raw.id]

                if decision is None:
                    batch_result.error_count += 1
                    batch_result.errors.append(f"raw_id={raw.id}: {reason}")
                    continue

                existing_curated = db.scalar(
                    select(CuratedNotice).where(CuratedNotice.raw_notice_id == raw.id)
                )

                if decision is False:
                    raw.status = "filtered_l3"
                    raw.filter_reason = reason or "L3语义判定非目标重要通知"
                    if existing_curated is not None:
                        if existing_curated.event_group_id is not None:
                            touched_group_ids.add(existing_curated.event_group_id)
                        db.delete(existing_curated)
                        db.flush()
                    batch_result.filtered_l3_count += 1
                    continue

                # 有效重要通知：创建或原地升级 CuratedNotice（保留用户星标/已读/不感兴趣/推送状态）
                deadlines_json = json.dumps(payload["deadlines"], ensure_ascii=False)
                if existing_curated is None:
                    curated = CuratedNotice(
                        raw_notice_id=raw.id,
                        is_important=True,
                        priority=payload["priority"],
                        category=payload["category"],
                        title=payload["title"],
                        summary=payload["summary"],
                        target_audience=payload["target_audience"],
                        start_at=payload["start_at"],
                        start_at_text=payload["start_at_text"],
                        deadlines_json=deadlines_json,
                        earliest_deadline=payload["earliest_deadline"],
                        evidence_quote=payload["evidence_quote"],
                        llm_model=payload["llm_model"],
                        llm_raw_json=payload["llm_raw_json"],
                        push_status="pending",
                    )
                    db.add(curated)
                    db.flush()
                else:
                    curated = existing_curated
                    curated.is_important = True
                    curated.priority = payload["priority"]
                    curated.category = payload["category"]
                    curated.title = payload["title"]
                    curated.summary = payload["summary"]
                    curated.target_audience = payload["target_audience"]
                    curated.start_at = payload["start_at"]
                    curated.start_at_text = payload["start_at_text"]
                    curated.deadlines_json = deadlines_json
                    curated.earliest_deadline = payload["earliest_deadline"]
                    curated.evidence_quote = payload["evidence_quote"]
                    curated.llm_model = payload["llm_model"]
                    curated.llm_raw_json = payload["llm_raw_json"]
                    curated.updated_at = utcnow()
                    db.flush()
                    if curated.event_group_id is not None:
                        touched_group_ids.add(curated.event_group_id)

                raw.status = "processed_l3"
                raw.filter_reason = None
                batch_result.curated_count += 1
                batch_result.curated_ids.append(curated.id)
                if is_fallback_upgrade:
                    batch_result.upgraded_fallback_count += 1

            # 同步刷新所有受影响的 EventGroup（清空已全被 L3 剔除的空事件组，重算摘要/优先级/截止时间）
            for gid in touched_group_ids:
                grp = db.get(EventGroup, gid)
                if grp is None:
                    continue
                remaining_cnt = int(
                    db.scalar(
                        select(func.count(CuratedNotice.id)).where(
                            CuratedNotice.event_group_id == gid
                        )
                    )
                    or 0
                )
                if remaining_cnt == 0:
                    db.delete(grp)
                else:
                    if remaining_cnt == 1:
                        only_member = db.scalar(
                            select(CuratedNotice).where(CuratedNotice.event_group_id == gid)
                        )
                        if only_member is not None and only_member.title:
                            grp.canonical_title = only_member.title
                    refresh_event_group(db, grp)

        return batch_result
