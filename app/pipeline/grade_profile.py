"""年级与专业画像（大一～大四、研一～研三 + 土木学院五大专业）偏好持久化与针对性权重引擎。

核心原则：
- 年级画像：支持紧急性重算与可选「仅看本年级适用」；
- 专业画像：严格遵循「只加强当前专业相关性权重，其他不变」——永不因专业筛选而隐藏、删除或降级通用/跨专业通知，
  仅对命中当前专业词库的通知附加加分、专业强相关徽章与优先级上调（最多 +1 档，封顶 P0）并在同级排序中前置。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

VALID_GRADES: tuple[str, ...] = ("all", "ug1", "ug2", "ug3", "ug4", "pg1", "pg2", "pg3")

VALID_MAJORS: tuple[str, ...] = (
    "all",
    "civil",
    "smart_build",
    "traffic",
    "eng_mgmt",
    "hydraulic",
)

MAJOR_LABELS: dict[str, str] = {
    "all": "全部专业（本院通用）",
    "civil": "土木工程（结构/岩土/桥隧/市政）",
    "smart_build": "智能建造（BIM/CIM/数字化/AI）",
    "traffic": "交通工程 / 交通运输（轨交/路桥/智慧交通）",
    "eng_mgmt": "工程管理（造价/项目管理/房地产/MEM）",
    "hydraulic": "水利与海洋工程（滨海土木/水务）",
}

MAJOR_SHORT_LABELS: dict[str, str] = {
    "all": "本院通用",
    "civil": "土木结构",
    "smart_build": "智能建造",
    "traffic": "交通专业",
    "eng_mgmt": "工程管理",
    "hydraulic": "水利海洋",
}

# 每个专业对应的精准加权词库：(关键词, 权重)
MAJOR_KEYWORDS: dict[str, list[tuple[str, int]]] = {
    "civil": [
        ("土木工程", 12),
        ("结构设计竞赛", 15),
        ("结构设计", 12),
        ("结构工程", 12),
        ("岩土工程", 12),
        ("岩土", 10),
        ("桥隧", 12),
        ("桥梁工程", 12),
        ("桥梁", 8),
        ("隧道工程", 12),
        ("隧道", 8),
        ("市政工程", 12),
        ("地下空间", 10),
        ("防灾减灾", 10),
        ("钢结构", 10),
        ("混凝土", 8),
        ("抗震", 8),
        ("建筑结构", 10),
        ("建工", 8),
        ("成图大赛", 10),
        ("先进成图", 10),
        ("力学竞赛", 10),
        ("中建科工", 10),
        ("中建", 8),
        ("中铁", 8),
        ("中交", 8),
        ("建科院", 8),
        ("勘察设计", 8),
        ("华森", 8),
        ("筑博", 8),
    ],
    "smart_build": [
        ("智能建造", 15),
        ("BIM", 14),
        ("CIM", 14),
        ("数字建造", 12),
        ("建筑信息模型", 12),
        ("数字孪生", 12),
        ("智慧城市", 12),
        ("智慧工地", 12),
        ("装配式", 10),
        ("建筑机器人", 12),
        ("机器人", 8),
        ("人工智能", 10),
        ("AI大赛", 10),
        ("数智", 10),
        ("数字化", 8),
        ("数学建模", 10),
        ("数模", 10),
        ("智能运维", 10),
        ("无人机", 8),
        ("GIS", 10),
        ("测绘", 8),
        ("物联网", 8),
        ("大数据", 8),
        ("广联达", 10),
        ("盈建科", 10),
        ("迈达斯", 10),
    ],
    "traffic": [
        ("交通工程", 15),
        ("交通运输", 15),
        ("轨道交通", 14),
        ("智慧交通", 14),
        ("交通基础设施", 12),
        ("交通强国", 12),
        ("交通科技大赛", 15),
        ("交通科技", 12),
        ("交通规划", 12),
        ("城市交通", 10),
        ("综合交通", 10),
        ("路桥", 10),
        ("道路工程", 12),
        ("高速公路", 10),
        ("深铁", 12),
        ("深圳地铁", 12),
        ("地铁", 8),
        ("车路协同", 10),
        ("自动驾驶", 10),
        ("交研院", 10),
        ("港口航道", 8),
        ("物流", 6),
    ],
    "eng_mgmt": [
        ("工程管理案例大赛", 15),
        ("工程管理", 15),
        ("工程造价", 14),
        ("造价", 10),
        ("项目管理", 12),
        ("建设管理", 12),
        ("管理科学与工程", 12),
        ("MEM", 12),
        ("工程经济", 12),
        ("房地产", 10),
        ("城市更新", 10),
        ("招投标", 10),
        ("全过程咨询", 10),
        ("建造师", 8),
        ("造价师", 10),
        ("监理", 8),
        ("万科", 10),
        ("华润置地", 10),
        ("保利", 8),
        ("招商蛇口", 10),
        ("中海地产", 10),
        ("深业", 8),
    ],
    "hydraulic": [
        ("水利与海洋工程", 15),
        ("海洋工程", 14),
        ("滨海土木", 15),
        ("海洋土木", 14),
        ("水利工程", 14),
        ("海岸工程", 12),
        ("滨海", 10),
        ("水务", 12),
        ("深圳水务", 12),
        ("水利水电", 12),
        ("海绵城市", 12),
        ("给排水", 10),
        ("港口航道", 10),
        ("港航", 10),
        ("防洪", 10),
        ("水资源", 10),
        ("水环境", 10),
        ("海洋强国", 10),
        ("海洋装备", 10),
        ("深海", 8),
        ("海洋", 8),
    ],
}

MAJOR_PROMPT_GUIDANCE: dict[str, str] = {
    "all": "当前未限定单一细分专业，请对土木与交通工程学院下属各专业通知一视同仁。",
    "civil": "当前用户专业为【土木工程（结构/岩土/桥隧/市政）】：请**仅对**涉及土木结构、岩土、桥隧、市政、结构设计竞赛、成图大赛、中建/中铁/中交/设计院招聘及土木科研的通知提高关注度与优先级（例如 P2→P1 或 P1→P0）；其他通用或跨专业通知请保持原样，**绝对不要因此剔除或降权**。",
    "smart_build": "当前用户专业为【智能建造（BIM/CIM/数字化/AI）】：请**仅对**涉及智能建造、BIM/CIM、数字孪生、智慧城市、人工智能、数学建模、装配式建筑、广联达/数字化工程岗位的通知提高关注度与优先级（例如 P2→P1 或 P1→P0）；其他通用或跨专业通知请保持原样，**绝对不要因此剔除或降权**。",
    "traffic": "当前用户专业为【交通工程 / 交通运输（轨交/路桥/智慧交通）】：请**仅对**涉及交通工程、交通运输、轨道交通、深铁、智慧交通、路桥道路、交通科技大赛、交研院招聘及交通基础设施科研的通知提高关注度与优先级（例如 P2→P1 或 P1→P0）；其他通用或跨专业通知请保持原样，**绝对不要因此剔除或降权**。",
    "eng_mgmt": "当前用户专业为【工程管理（造价/项目管理/房地产/MEM）】：请**仅对**涉及工程管理、工程造价、项目管理、管理科学与工程、MEM、工程管理案例大赛、房地产/城市更新/招投标咨询岗位的通知提高关注度与优先级（例如 P2→P1 或 P1→P0）；其他通用或跨专业通知请保持原样，**绝对不要因此剔除或降权**。",
    "hydraulic": "当前用户专业为【水利与海洋工程（滨海土木/水务）】：请**仅对**涉及水利与海洋工程、滨海土木、海岸/港航、水务/深圳水务、海绵城市、海洋装备与水环境科研/竞赛/招聘的通知提高关注度与优先级（例如 P2→P1 或 P1→P0）；其他通用或跨专业通知请保持原样，**绝对不要因此剔除或降权**。",
}

MAJOR_L2_BONUS: float = 16.0
CUSTOM_KEYWORD_L1_EXEMPT_BONUS: float = 15.0
CUSTOM_KEYWORD_L2_TITLE_BONUS: float = 30.0
CUSTOM_KEYWORD_L2_BODY_BONUS: float = 20.0
VALID_KEYWORD_AGE_DAYS: tuple[int, ...] = (14, 30, 60, 90)
DEFAULT_KEYWORD_AGE_DAYS: int = 30
_YEAR_IN_TITLE_RE = re.compile(r"\b(20[12]\d)\b")


def normalize_keyword_max_age_days(raw_value: Any) -> int:
    try:
        days = int(raw_value)
    except (TypeError, ValueError):
        return DEFAULT_KEYWORD_AGE_DAYS
    if days < 1:
        return DEFAULT_KEYWORD_AGE_DAYS
    return min(days, 365)


def is_notice_within_keyword_window(
    *,
    is_expired: bool,
    earliest_deadline: datetime | None,
    published_dt: datetime | None = None,
    published_at: str | None = None,
    title: str = "",
    now: datetime | None = None,
    max_age_days: int = DEFAULT_KEYWORD_AGE_DAYS,
) -> bool:
    """判断通知是否处于自定义关注词的有效时效窗口内（排除已截止与久远历史旧闻）。

    规则：
    1. 明确已截止（`is_expired=True` 或 `earliest_deadline < now`）：直接排除（返回 False）；
    2. 存在尚未过期的未来截止时间（`earliest_deadline >= now`）：放行（返回 True）；
    3. 无未来截止时间：要求发布日期在最近 `max_age_days` 天内；无发布日期时禁止命中明显往年标题（如 2024）。
    """
    from app.db.models import utcnow
    from app.db.session import parse_datetime_soft

    ref_now = now or utcnow()
    if is_expired:
        return False
    if earliest_deadline is not None:
        return earliest_deadline >= ref_now

    pub = published_dt or parse_datetime_soft(published_at)
    if pub is not None:
        cutoff = ref_now - timedelta(days=normalize_keyword_max_age_days(max_age_days))
        return pub.date() >= cutoff.date()

    years = [int(y) for y in _YEAR_IN_TITLE_RE.findall(title or "")]
    if years and max(years) < ref_now.year:
        return False
    return True


def normalize_custom_keywords(raw_keywords: list[str] | tuple[str, ...] | None) -> list[str]:
    """清洗并去重用户自定义关注词（保留原始顺序、大小写去重、过滤空串）。"""
    if not raw_keywords:
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_keywords:
        kw = re.sub(r"\s+", " ", str(item or "")).strip()
        if not kw:
            continue
        key = kw.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(kw[:40])
    return cleaned

GRADE_LABELS: dict[str, str] = {
    "all": "全年级通用",
    "ug1": "大一",
    "ug2": "大二",
    "ug3": "大三",
    "ug4": "大四",
    "pg1": "研一",
    "pg2": "研二",
    "pg3": "研三",
}

GRADE_PROMPT_GUIDANCE: dict[str, str] = {
    "all": "当前为全年级通用模式（兼顾深大土木本科大一～大四与研究生研一～研三）。",
    "ug1": "当前用户为【大一本科生】：请高优关注本科/新生奖助学金、金种子/大创低年级招募、选课与转专业；纯研究生专属（硕士盲审/开题/研创网）及应届秋招全职岗请降权。",
    "ug2": "当前用户为【大二本科生】：请高优关注结构设计竞赛、BIM/CIM、数模、挑战杯、荔园挑战、大创、本科奖助学金与海外交换访学；研究生专属与应届校招全职岗请降权。",
    "ug3": "当前用户为【大三本科生】：请将推免/保研资格认定、暑期实习招聘会、奖学金申请与高水平学科竞赛设为最高优先级（P0）；纯研究生专属事项请降权。",
    "ug4": "当前用户为【大四本科生】：请将校园招聘会、大型双选会、秋招春招宣讲会、选调生、本科毕业设计/答辩与毕业班奖助学金设为 P0 极紧急（保研生可兼看研创网赛事）。",
    "pg1": "当前用户为【研一硕士/博士生】：请高优关注中国研究生创新实践系列大赛（研创网）、研究生奖助学金与研究生培养选课；仅限本科生通知（推免/大创/本科选课）请降权或剔除。",
    "pg2": "当前用户为【研二研究生】：请将研究生国家奖学金/冠名奖助学金、研创网系列大赛、硕士开题/中期考核及暑期名企实习招聘设为高优（P0/P1）；仅限本科生通知请剔除。",
    "pg3": "当前用户为【研三毕业年级研究生】：请将校园招聘会/双选会/秋招春招/选调生/人才引进及硕士学位论文盲审/送审/答辩设为 P0 极紧急死线；仅限本科生或低年级培育项目请降权/剔除。",
}


@dataclass
class UserPreferences:
    """持久化于 data/preferences.json 的用户个人偏好（年级 + 专业 + 自定义重点关注词）。"""

    grade: str = "all"
    major: str = "all"
    only_suitable: bool = False
    custom_keywords: list[str] = field(default_factory=list)
    keyword_max_age_days: int = DEFAULT_KEYWORD_AGE_DAYS

    def normalized(self) -> "UserPreferences":
        g = (self.grade or "all").strip().lower()
        if g not in VALID_GRADES:
            g = "all"
        m = (self.major or "all").strip().lower()
        if m not in VALID_MAJORS:
            m = "all"
        kws = normalize_custom_keywords(self.custom_keywords)
        age_days = normalize_keyword_max_age_days(self.keyword_max_age_days)
        return UserPreferences(
            grade=g,
            major=m,
            only_suitable=bool(self.only_suitable),
            custom_keywords=kws,
            keyword_max_age_days=age_days,
        )

    def to_dict(self) -> dict[str, Any]:
        norm = self.normalized()
        return {
            **asdict(norm),
            "grade_label": GRADE_LABELS[norm.grade],
            "major_label": MAJOR_LABELS[norm.major],
            "available_grades": [
                {"code": code, "label": GRADE_LABELS[code]} for code in VALID_GRADES
            ],
            "available_majors": [
                {"code": code, "label": MAJOR_LABELS[code]} for code in VALID_MAJORS
            ],
            "available_keyword_age_days": list(VALID_KEYWORD_AGE_DAYS),
        }


@dataclass
class CustomKeywordEvaluation:
    """自定义重点关注词匹配与高度匹配判定结果。"""

    is_match: bool = False
    is_high_match: bool = False
    matched_keywords: list[str] = field(default_factory=list)
    title_hits: list[str] = field(default_factory=list)
    body_hits: list[str] = field(default_factory=list)
    boost_score: int = 0
    alert_hash: str = ""


@dataclass
class GradeEvaluation:
    """针对当前所选年级的紧急性与适用度重算结果。"""

    grade: str
    effective_priority: str
    suitable: bool
    reason_tag: str = ""
    is_upgraded: bool = False
    is_downgraded: bool = False


@dataclass
class MajorEvaluation:
    """针对当前所选专业的相关性加权结果（仅正向加权，绝不降权或过滤）。"""

    major: str
    matched: bool = False
    boost_score: int = 0
    matched_terms: list[str] = field(default_factory=list)
    short_label: str = ""
    badge_tag: str = ""
    should_upgrade_priority: bool = False


def get_preferences_path(project_root: Path) -> Path:
    return project_root / "data" / "preferences.json"


def load_preferences(path: Path) -> UserPreferences:
    if not path.exists():
        return UserPreferences()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw_kws = raw.get("custom_keywords")
            kws = raw_kws if isinstance(raw_kws, list) else []
            return UserPreferences(
                grade=str(raw.get("grade", "all")),
                major=str(raw.get("major", "all")),
                only_suitable=bool(raw.get("only_suitable", False)),
                custom_keywords=kws,
                keyword_max_age_days=normalize_keyword_max_age_days(
                    raw.get("keyword_max_age_days", DEFAULT_KEYWORD_AGE_DAYS)
                ),
            ).normalized()
    except Exception:
        pass
    return UserPreferences()


def save_preferences(path: Path, prefs: UserPreferences) -> UserPreferences:
    norm = prefs.normalized()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "grade": norm.grade,
                "major": norm.major,
                "only_suitable": norm.only_suitable,
                "custom_keywords": norm.custom_keywords,
                "keyword_max_age_days": norm.keyword_max_age_days,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return norm


def build_grade_prompt_context(grade: str) -> str:
    g = (grade or "all").strip().lower()
    return GRADE_PROMPT_GUIDANCE.get(g, GRADE_PROMPT_GUIDANCE["all"])


def build_major_prompt_context(major: str) -> str:
    m = (major or "all").strip().lower()
    return MAJOR_PROMPT_GUIDANCE.get(m, MAJOR_PROMPT_GUIDANCE["all"])


def build_custom_keywords_prompt_context(custom_keywords: list[str] | None) -> str:
    kws = normalize_custom_keywords(custom_keywords)
    if not kws:
        return "当前未配置自定义重点监控关键词。"
    joined = "、".join(f"「{k}」" for k in kws)
    return (
        f"用户手动设置了以下重点监控关键词：{joined}。\n"
        "凡与上述任意自定义关注词实质相关的通知（包括对应赛事、奖助、企业招聘、实习或教务项目），"
        "请**务必优先保留（is_important=true）并将优先级上调至 P0**，并在摘要中明确突出与该关注词相关的核心行动要求与截止日期；"
        "仅当通知属于纯粹赛后喜报或与关注词毫无实质关联的无关噪音时才可剔除。"
    )


def _count_term_occurrences(text_lower: str, term_lower: str) -> int:
    if not text_lower or not term_lower:
        return 0
    if term_lower.isascii() and len(term_lower) <= 3:
        return len(re.findall(rf"(?<![a-z0-9]){re.escape(term_lower)}(?![a-z0-9])", text_lower))
    return text_lower.count(term_lower)


def evaluate_custom_keywords(
    text_title: str,
    text_summary: str = "",
    text_body: str = "",
    custom_keywords: list[str] | None = None,
) -> CustomKeywordEvaluation:
    """判定通知与用户自定义关注词的匹配及高度匹配状态。

    规则：
    - 大小写不敏感；支持空格分隔组合词（如 `"深铁 实习"` 要求所有子词同时出现）；
    - 高度匹配（`is_high_match=True`）：标题直接命中任一关注词，或正文+摘要中某词出现 >= 2 次，
      或同时命中 >= 2 个不同关注词；
    - 普通匹配（`is_match=True`）：摘要/正文中命中 1 次关注词。
    """
    kws = normalize_custom_keywords(custom_keywords)
    if not kws:
        return CustomKeywordEvaluation()

    title_lower = (text_title or "").lower()
    body_lower = f"{text_summary or ''}\n{(text_body or '')[:4000]}".lower()
    full_lower = f"{title_lower}\n{body_lower}"

    matched_keywords: list[str] = []
    title_hits: list[str] = []
    body_hits: list[str] = []
    has_repeated_body_hit = False
    boost_score = 0

    for kw in kws:
        tokens = [tok for tok in kw.lower().split(" ") if tok]
        if not tokens:
            continue

        # 标题直接命中：所有子词均出现在标题中
        in_title = all(_count_term_occurrences(title_lower, tok) >= 1 for tok in tokens)
        if in_title:
            matched_keywords.append(kw)
            title_hits.append(kw)
            boost_score += int(CUSTOM_KEYWORD_L2_TITLE_BONUS)
            continue

        # 全文（标题+摘要+正文）命中：支持组合词跨标题与正文匹配
        in_full = all(_count_term_occurrences(full_lower, tok) >= 1 for tok in tokens)
        if in_full:
            matched_keywords.append(kw)
            body_hits.append(kw)
            boost_score += int(CUSTOM_KEYWORD_L2_BODY_BONUS)
            # 摘要+正文中出现 >= 2 次（组合词取所有子词最小出现次数）
            min_body_cnt = min(_count_term_occurrences(body_lower, tok) for tok in tokens)
            if min_body_cnt >= 2:
                has_repeated_body_hit = True

    if not matched_keywords:
        return CustomKeywordEvaluation()

    is_high_match = bool(title_hits) or has_repeated_body_hit or (len(matched_keywords) >= 2)
    hash_seed = "|".join(sorted(k.lower() for k in matched_keywords))
    alert_hash = hashlib.sha256(hash_seed.encode("utf-8")).hexdigest()[:16]

    return CustomKeywordEvaluation(
        is_match=True,
        is_high_match=is_high_match,
        matched_keywords=matched_keywords,
        title_hits=title_hits,
        body_hits=body_hits,
        boost_score=boost_score,
        alert_hash=alert_hash,
    )


def upgrade_priority_one_tier(priority: str) -> str:
    """将优先级最多上调 1 档（P2->P1, P1->P0, P0->P0）。"""
    p = (priority or "P2").strip().upper()
    if p == "P2":
        return "P1"
    if p == "P1":
        return "P0"
    return "P0"


# 学院全称中的“交通工程”字样属于发文机构名称，不应误触发交通专业加权
_COLLEGE_BOILERPLATE_RE = re.compile(r"(?:深圳大学)?土木与交通工程(?:学)?院")


def evaluate_major_relevance(
    *,
    title: str,
    summary: str = "",
    content: str = "",
    category: str = "",
    major: str = "all",
) -> MajorEvaluation:
    """评估通知与当前所选专业的相关性（严格只做正向加权，未命中返回 matched=False 且零影响）。"""
    m = (major or "all").strip().lower()
    if m == "all" or m not in MAJOR_KEYWORDS:
        return MajorEvaluation(major="all", short_label=MAJOR_SHORT_LABELS["all"])

    # 剥离学院全称 boilerplate，避免“土木与交通工程学院”误命中“交通工程”
    clean_title = _COLLEGE_BOILERPLATE_RE.sub(" ", title or "")
    clean_summary = _COLLEGE_BOILERPLATE_RE.sub(" ", summary or "")
    clean_content = _COLLEGE_BOILERPLATE_RE.sub(" ", (content or "")[:1500])

    # 标题权重高于正文，最长词优先避免子串重复计分
    title_corpus = f"{clean_title}\n{category or ''}".lower()
    body_corpus = f"{clean_summary}\n{clean_content}".lower()
    sorted_terms = sorted(MAJOR_KEYWORDS[m], key=lambda kv: (len(kv[0]), kv[1]), reverse=True)

    working_title = title_corpus
    working_body = body_corpus
    matched_terms: list[str] = []
    raw_score = 0

    for term, weight in sorted_terms:
        tl = term.lower()
        # 短英文缩写（BIM/CIM/GIS/MEM）使用词边界防止误命中普通英文单词
        if tl.isascii() and len(tl) <= 4:
            pat = re.compile(rf"(?<![a-z0-9]){re.escape(tl)}(?![a-z0-9])", re.IGNORECASE)
            in_title = bool(pat.search(working_title))
            in_body = bool(pat.search(working_body))
            if in_title or in_body:
                matched_terms.append(term)
                raw_score += weight + (4 if in_title else 0)
                working_title = pat.sub(" ", working_title)
                working_body = pat.sub(" ", working_body)
        else:
            in_title = tl in working_title
            in_body = tl in working_body
            if in_title or in_body:
                matched_terms.append(term)
                raw_score += weight + (4 if in_title else 0)
                working_title = working_title.replace(tl, "\x00" * len(tl))
                working_body = working_body.replace(tl, "\x00" * len(tl))

    if not matched_terms:
        return MajorEvaluation(major=m, short_label=MAJOR_SHORT_LABELS[m])

    boost_score = min(raw_score, 30)
    short_label = MAJOR_SHORT_LABELS[m]
    should_upgrade = boost_score >= 12 or len(matched_terms) >= 2
    return MajorEvaluation(
        major=m,
        matched=True,
        boost_score=boost_score,
        matched_terms=matched_terms[:6],
        short_label=short_label,
        badge_tag=f"🎯 {short_label}强相关",
        should_upgrade_priority=should_upgrade,
    )


def _upgrade_priority(base: str, target: str = "P0") -> str:
    rank = {"P0": 0, "P1": 1, "P2": 2}
    return target if rank.get(target, 2) < rank.get(base, 2) else base


def _downgrade_priority(base: str, target: str = "P2") -> str:
    rank = {"P0": 0, "P1": 1, "P2": 2}
    return target if rank.get(target, 2) > rank.get(base, 2) else base


def evaluate_for_grade(
    *,
    base_priority: str,
    category: str,
    title: str,
    summary: str = "",
    target_audience: str = "",
    source_ids: set[str] | list[str] | None = None,
    grade: str = "all",
) -> GradeEvaluation:
    """根据所选年级动态重算通知的 `effective_priority`、是否适合本年级及提示标签。"""
    g = (grade or "all").strip().lower()
    base = base_priority if base_priority in ("P0", "P1", "P2") else "P2"
    if g == "all" or g not in VALID_GRADES:
        return GradeEvaluation(grade="all", effective_priority=base, suitable=True)

    sources = set(source_ids or ())
    corpus = f"{title}\n{summary}\n{target_audience}"

    mentions_ug = bool(re.search(r"本科生|本科|大一|大二|大三|大四", corpus))
    mentions_pg = bool(re.search(r"研究生|硕士|博士|研一|研二|研三", corpus))
    is_both_levels = mentions_ug and mentions_pg

    is_pg_comp = (
        ("cpipc" in sources)
        or bool(re.search(r"研创网|中国研究生.*(大赛|竞赛)|研究生智慧城市|研究生数学建模|研究生人工智能", corpus))
    )
    is_tuimian = (not is_pg_comp) and bool(re.search(r"推免|推荐免试|保研", corpus))
    is_ug_thesis = bool(re.search(r"本科毕业设计|本科毕业论文|毕业设计", corpus))
    is_pg_thesis = bool(re.search(r"硕士学位论文|博士学位论文|论文盲审|盲审送审|硕士.*答辩", corpus))
    is_pg_proposal = bool(re.search(r"硕士.*开题|研究生.*开题|中期考核", corpus))
    is_ug_only = (
        is_tuimian
        or is_ug_thesis
        or bool(re.search(r"本科生选课|转专业|国家励志奖学金|大学生创新创业训练|大创", corpus))
        or (mentions_ug and not mentions_pg and not is_pg_comp)
    )
    is_pg_only_non_comp = (
        is_pg_thesis
        or is_pg_proposal
        or bool(re.search(r"研究生选课|研究生国家奖学金|研究生学业奖学金", corpus))
        or (mentions_pg and not mentions_ug and not is_pg_comp and not is_both_levels)
    )

    is_internship = bool(re.search(r"暑期实习|实习生招募|实习岗位|实习招聘", corpus))
    is_fulltime_job = (
        category == "招聘就业"
        or bool(re.search(r"招聘会|双选会|宣讲会|秋招|春招|校招|供需见面会|专场招聘|选调生|人才引进", corpus))
    )
    is_scholarship = (
        category == "奖助评优"
        or bool(re.search(r"奖学金|助学金|正中关爱|国奖|资助|评优", corpus))
    )
    is_competition = (
        category == "学科竞赛"
        or is_pg_comp
        or bool(re.search(r"竞赛|大赛|金种子|挑战杯|荔园挑战|结构设计|大创|BIM|CIM|数学建模", corpus))
    )
    is_exchange = (
        category == "国际交流"
        or bool(re.search(r"交换生|访学|海外高校|国际交流", corpus))
    )
    is_low_grade_seed = bool(re.search(r"新生|大一|金种子|大创|转专业|本科生选课", corpus))

    eff = base
    suitable = True
    tag = ""

    # ======================== 本科生（大一～大四） ========================
    if g == "ug1":
        if is_pg_only_non_comp or is_pg_comp:
            suitable, eff, tag = False, "P2", "研究生专属"
        elif is_fulltime_job and not is_internship:
            eff, tag = "P2", "偏高年级·可先了解"
        elif is_tuimian or is_ug_thesis:
            eff, tag = "P2", "偏高年级·提前了解"
        elif is_scholarship:
            eff, tag = _upgrade_priority(base, "P0" if base != "P2" else "P1"), "💰大一奖助推荐"
        elif is_low_grade_seed:
            eff, tag = _upgrade_priority(base, "P0" if "金种子" in corpus or "选课" in corpus else "P1"), "🌱大一成长推荐"
        elif is_competition:
            eff, tag = _upgrade_priority(base, "P1"), "🌱大一科创入门"

    elif g == "ug2":
        if is_pg_only_non_comp or is_pg_comp:
            suitable, eff, tag = False, "P2", "研究生专属"
        elif is_fulltime_job and not is_internship:
            eff, tag = "P2", "偏高年级·可先了解"
        elif is_ug_thesis:
            eff, tag = "P2", "偏高年级·提前了解"
        elif is_competition:
            eff, tag = _upgrade_priority(base, "P0"), "🏆大二竞赛黄金期"
        elif is_exchange:
            eff, tag = _upgrade_priority(base, "P0" if base == "P0" else "P1"), "🌍大二交流访学优选"
        elif is_scholarship:
            eff, tag = _upgrade_priority(base, "P0" if base != "P2" else "P1"), "💰本科奖助重点"

    elif g == "ug3":
        if is_pg_only_non_comp or is_pg_comp:
            suitable, eff, tag = False, "P2", "研究生专属"
        elif is_tuimian:
            eff, tag = "P0", "🔥大三保研关键"
        elif is_internship or (is_fulltime_job and "实习" in corpus):
            eff, tag = _upgrade_priority(base, "P0"), "🔥大三实习关键"
        elif is_scholarship:
            eff, tag = _upgrade_priority(base, "P0"), "💰大三保研/评优奖助"
        elif is_competition:
            eff, tag = _upgrade_priority(base, "P0" if base != "P2" else "P1"), "🏆大三冲刺竞赛"

    elif g == "ug4":
        if is_pg_only_non_comp:
            suitable, eff, tag = False, "P2", "研究生专属"
        elif is_fulltime_job:
            eff, tag = "P0", "🔥毕业求职关键"
        elif is_ug_thesis:
            eff, tag = "P0", "🔥大四毕业死线"
        elif is_pg_comp:
            suitable, eff, tag = True, _downgrade_priority(base, "P1"), "研创网·保研生可报"
        elif is_scholarship:
            eff, tag = _upgrade_priority(base, "P0" if base != "P2" else "P1"), "💰毕业班奖助"

    # ======================== 研究生（研一～研三） ========================
    elif g == "pg1":
        if is_tuimian or is_ug_thesis or (is_ug_only and not is_both_levels):
            suitable, eff, tag = False, "P2", "本科生专属"
        elif is_pg_comp or is_competition:
            eff, tag = _upgrade_priority(base, "P0" if is_pg_comp else "P1"), "🏆研一重点赛事"
        elif is_scholarship:
            eff, tag = _upgrade_priority(base, "P0" if base != "P2" else "P1"), "💰研一奖助重点"
        elif is_fulltime_job and not is_internship:
            eff, tag = "P2", "偏毕业年级·可先了解"

    elif g == "pg2":
        if is_tuimian or is_ug_thesis or (is_ug_only and not is_both_levels):
            suitable, eff, tag = False, "P2", "本科生专属"
        elif is_scholarship:
            eff, tag = "P0", "💰研二核心奖助"
        elif is_pg_proposal:
            eff, tag = "P0", "📌研二开题/中期关键"
        elif is_pg_comp or is_competition:
            eff, tag = _upgrade_priority(base, "P0" if is_pg_comp else "P1"), "🏆研二重点赛事"
        elif is_internship or is_fulltime_job:
            eff, tag = _upgrade_priority(base, "P0" if is_internship else "P1"), "💼研二名企实习关键"

    elif g == "pg3":
        if is_tuimian or is_ug_thesis or (is_ug_only and not is_both_levels):
            suitable, eff, tag = False, "P2", "本科生专属"
        elif is_fulltime_job:
            eff, tag = "P0", "🔥毕业求职关键"
        elif is_pg_thesis:
            eff, tag = "P0", "🔥研三毕业死线"
        elif is_low_grade_seed and not is_scholarship:
            suitable, eff, tag = False, "P2", "偏低年级培育项目"
        elif is_scholarship:
            eff, tag = _upgrade_priority(base, "P0" if base != "P2" else "P1"), "💰毕业年级奖助"

    rank = {"P0": 0, "P1": 1, "P2": 2}
    return GradeEvaluation(
        grade=g,
        effective_priority=eff,
        suitable=suitable,
        reason_tag=tag,
        is_upgraded=rank[eff] < rank[base],
        is_downgraded=rank[eff] > rank[base],
    )
