"""采集器统一数据结构、HTML 清洗工具与水位线增量回溯基类。"""

from __future__ import annotations

import logging
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from app.db.session import compute_url_hash, normalize_url

logger = logging.getLogger(__name__)

ATTACHMENT_EXTENSIONS = (
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".zip",
    ".rar",
    ".7z",
    ".wps",
    ".et",
)

DATE_PATTERN = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")

# 列表页误拼接标题清洗正则（兼容研创网与深大土木官网）
_LEADING_DATE_PREFIX_RE = re.compile(
    r"^(?:(?:当届\s+)?\d{1,2}\s+20\d{2}-\d{1,2}\s+|当届\s+|20\d{2}[./-]\d{1,2}[./-]\d{1,2}\s+)"
)
_TRAILING_DATE_PIN_RE = re.compile(
    r"(?:\s+20\d{2}-\d{1,2}-\d{1,2})?(?:\s+置顶)?$"
)
_TITLE_ENDING_SPLIT_RE = re.compile(
    r"^(.{8,90}?(?:的通知|的函|的公告|的公示|邀请函|参赛指南|获奖名单|获奖情况|成绩公示|结果公示|"
    r"入围名单|拟获奖名单|项目要求|赛程一览|正式发布|正式启动|正式上线|课程上线|专题讲座|"
    r"线上宣讲会|宣讲会|系列培训|项目资助|实施方案|工作方案|评选通知|申报通知|征集通知|"
    r"招募通知|选拔通知|评审结果|开赛通知|延期通知|补充通知|会议通知|比赛通知|报名通知|"
    r"大赛通知|竞赛通知|评选结果|名单公布|名单公示)(?:[（(][^）)]{1,18}[）)])?)\s+(.{8,})$"
)
_BODY_STARTER_SPLIT_RE = re.compile(
    r"\s+(?=(?:各省级|各研究生|有关研究生|各有关|各参赛|各学院|各单位|各高校|各赛区|各位|"
    r"各组委会|各高校研招|各培养单位|序号|在线阅读|课程简介|直播时间|讲座时间|活动时间|"
    r"报告时间|比赛时间|报名时间|举办时间|宣讲时间|时间[:：]|地点[:：]|一、|（一）|随着|"
    r"为深入|为进一步|为落实|为夯实|为培养|为加强|为促进|为激发|为全面|为做好|为推动|"
    r"为鼓励|为响应|为迎接|为提升|为拓宽|为帮助|为丰富|根据《|按照《|经研究|经专家|经学院|"
    r"经评审|近日[，,]|日前[，,]|近期[，,]|本学期|本次|本届|20\d{2}\s*年\s*\d{1,2}\s*月))"
)
_PUNCT_SPACE_BODY_RE = re.compile(r"(?<=[！!？?。])\s+(?=\S{12,})")


def split_glued_title(raw_title: str) -> tuple[str, str]:
    """将列表页 `<a>` 标签误拼接的「标题 + 正文摘要」拆分为 `(干净短标题, 剥离出的摘要)`。

    特性：
    - 自动剥离前导日期前缀（如 `2026.11.20 `、`02 2026-09 `）与尾随日期/置顶标记；
    - 精准识别公文结尾（的通知/的函/邀请函/获奖名单/正式上线等）、正文称呼/导语、重复标题前缀与句末标点空格；
    - 幂等安全：对已干净的短标题直接原样返回 `(title, "")`。
    """
    text = re.sub(r"\s+", " ", (raw_title or "")).strip()
    if not text:
        return "", ""

    # 1. 剥离列表前导日期 / 当届 / 尾随日期与置顶
    prev = None
    while prev != text:
        prev = text
        text = _LEADING_DATE_PREFIX_RE.sub("", text).strip()
    text = _TRAILING_DATE_PIN_RE.sub("", text).strip()
    if not text:
        return "", ""

    # 2. 检查显式公文/活动标题结尾 + 空格 + 正文
    m_end = _TITLE_ENDING_SPLIT_RE.match(text)
    if m_end:
        left, right = m_end.group(1).strip(), m_end.group(2).strip()
        if len(left) >= 8 and len(right) >= 8:
            return left, right

    # 3. 检查空格后的正文称呼/导语起始（如「各研究生培养单位：」「为落实...」「课程简介」「2026年11月...」）
    for m_body in _BODY_STARTER_SPLIT_RE.finditer(text):
        pos = m_body.start()
        if pos >= 8:
            left = text[:pos].strip()
            right = text[m_body.end() :].strip()
            if len(left) >= 8 and len(right) >= 8:
                return left, right

    # 4. 检查正文以重复标题片段开头（如「第十二届...项目要求 第十二届...最新企业赛题项目要求：」）
    if " " in text and len(text) > 45:
        for m_sp in re.finditer(r"\s+", text):
            pos = m_sp.start()
            if pos < 10 or pos > 85:
                continue
            left = text[:pos].strip()
            right = text[m_sp.end() :].strip()
            if len(right) < 12:
                continue
            probe = re.sub(r"^(?:关于(?:举办|开展|征集|公布|公示)?|【[^】]{1,8}】)", "", left)
            if len(probe) >= 8 and right.startswith(probe[:8]):
                return left, right

    # 5. 检查标题句末强标点（！/？/。）+ 空格 + 长正文
    for m_p in _PUNCT_SPACE_BODY_RE.finditer(text):
        pos = m_p.start()
        if 12 <= pos <= 90:
            left = text[:pos].strip()
            right = text[m_p.end() :].strip()
            if len(right) >= 12:
                return left, right

    # 6. 若仍过长（>75字），按空格后的长正文特征切分
    if len(text) > 75 and " " in text:
        for m_sp in re.finditer(r"\s+", text):
            pos = m_sp.start()
            if 12 <= pos <= 78:
                left = text[:pos].strip()
                right = text[m_sp.end() :].strip()
                if len(right) >= 25 and any(ch in right for ch in ("，", "。", "：", ":", "、", "；")):
                    return left, right

    # 7. 极端兜底：超过 95 字仍无空格时，在句号/分号处截断或柔和截断（保留全文至 excerpt）
    if len(text) > 95:
        m_stop = re.search(r"[。！？；;]", text[18:85])
        if m_stop:
            cut = 18 + m_stop.start()
            return text[:cut].strip(), text[cut + 1 :].strip()
        return text[:72].rstrip(" ，,、：:;") + "…", text

    return text, ""


def extract_title_and_snippet_from_link(link: Tag) -> tuple[str, str]:
    """优先从 `<a>` 内部子标题节点提取干净标题，避免把嵌套摘要 `<p>/<div>` 粘进标题。"""
    attr_title = str(link.get("title") or "").strip()
    if attr_title and len(attr_title) >= 4:
        clean_t, extra = split_glued_title(attr_title)
        full_text = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
        snippet = extra
        if not snippet and full_text and len(full_text) > len(clean_t) + 15:
            remainder = full_text.replace(attr_title, "", 1).strip()
            if len(remainder) >= 10:
                snippet = remainder
        return clean_t, snippet

    # 检查是否存在显式标题子标签（h1-h6 / .title / .tit / strong）
    title_child = link.select_one(
        "h1, h2, h3, h4, h5, h6, .title, .tit, .news-title, .notice-title, .item-title, strong"
    )
    if title_child is not None:
        child_text = re.sub(r"\s+", " ", title_child.get_text(" ", strip=True))
        if len(child_text) >= 6:
            clean_t, extra = split_glued_title(child_text)
            desc_parts: list[str] = []
            if extra:
                desc_parts.append(extra)
            for sib in link.select("p, .desc, .summary, .brief, .content, .abstract, .intro"):
                if sib is title_child or title_child in sib.parents:
                    continue
                t = re.sub(r"\s+", " ", sib.get_text(" ", strip=True))
                if t and t != child_text:
                    desc_parts.append(t)
            return clean_t, " ".join(desc_parts).strip()

    # 若无显式标题类，再检查直接块级子元素（如第一个非日期 div/p 为标题，其余为摘要）
    direct_blocks = [
        ch
        for ch in link.find_all(["div", "p", "span"], recursive=False)
        if re.sub(r"\s+", " ", ch.get_text(" ", strip=True))
    ]
    if len(direct_blocks) >= 2:
        non_date_texts: list[str] = []
        for blk in direct_blocks:
            blk_text = re.sub(r"\s+", " ", blk.get_text(" ", strip=True))
            # 跳过纯日期块（如 "2026.11.20" 或 "02 2026-09"）
            if re.fullmatch(
                r"(?:当届\s*)?(?:\d{1,2}\s+20\d{2}-\d{1,2}|20\d{2}[./-]\d{1,2}[./-]\d{1,2}|置顶)",
                blk_text,
            ):
                continue
            non_date_texts.append(blk_text)
        if len(non_date_texts) >= 2 and 6 <= len(non_date_texts[0]) <= 95:
            clean_t, extra = split_glued_title(non_date_texts[0])
            tail = " ".join([extra, *non_date_texts[1:]]).strip()
            return clean_t, tail

    raw_text = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
    return split_glued_title(raw_text)


class SourceAuthExpiredError(RuntimeError):
    """信源鉴权失效或登录态过期异常（如 we-mp-rss / wewe-rss / 公文通 Cookie 失效）。"""


class SourceRateLimitedError(RuntimeError):
    """信源触发临时频控限流异常（如微信公众平台 ret=200013 freq control）。"""


@dataclass
class Attachment:
    """通知附件结构。"""

    name: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "url": self.url}


@dataclass
class FetchedNotice:
    """四大信源统一输出的标准化通知对象。"""

    source_id: str
    title: str
    url: str
    channel: str = ""
    department: str = ""
    published_at: str = ""
    summary_snippet: str = ""
    content_text: str = ""
    content_html: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    extra_meta: dict[str, Any] = field(default_factory=dict)
    url_hash: str = ""

    def __post_init__(self) -> None:
        self.title = re.sub(r"\s+", " ", (self.title or "")).strip()
        self.url = (self.url or "").strip()
        self.channel = (self.channel or "").strip()
        self.department = (self.department or "").strip()
        self.published_at = (self.published_at or "").strip()
        if not self.url_hash and self.url:
            self.url_hash = compute_url_hash(self.url)

    def attachments_as_dicts(self) -> list[dict[str, str]]:
        return [att.to_dict() for att in self.attachments]


@dataclass
class ListPageResult:
    """单页列表抓取结果。"""

    items: list[FetchedNotice]
    has_next: bool = False
    next_url: str | None = None


@dataclass
class CollectorResult:
    """单个信源单次增量采集的汇总结果。"""

    source_id: str
    source_name: str
    status: str = "ok"  # ok / offline / auth_expired / empty / error
    notices: list[FetchedNotice] = field(default_factory=list)
    pages_fetched: int = 0
    stopped_by_watermark: bool = False
    skipped_existing: int = 0
    error_message: str | None = None
    watermark_url: str | None = None
    watermark_published_at: str | None = None


def extract_date_str(text: str) -> str:
    """从文本中提取标准化 YYYY-MM-DD 日期，未命中返回空字符串。"""
    if not text:
        return ""
    match = DATE_PATTERN.search(text)
    if not match:
        return ""
    year, month, day = match.groups()
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"


def clean_html_to_text(html_or_node: str | BeautifulSoup | Tag) -> str:
    """将 HTML 片段或 BeautifulSoup 节点清洗为干净可读的纯文本。"""
    if isinstance(html_or_node, str):
        if not html_or_node.strip():
            return ""
        soup = BeautifulSoup(html_or_node, "lxml")
    else:
        soup = BeautifulSoup(str(html_or_node), "lxml")

    for tag in soup(["script", "style", "noscript", "iframe", "svg"]):
        tag.decompose()

    raw_text = soup.get_text(separator="\n")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw_text.splitlines()]
    non_empty = [line for line in lines if line]
    return "\n".join(non_empty)


def extract_attachments_from_soup(
    soup: BeautifulSoup | Tag, base_url: str
) -> list[Attachment]:
    """提取常见办公文档及 VSB/公文通下载接口附件直链。"""
    attachments: list[Attachment] = []
    seen: set[str] = set()

    for link in soup.find_all("a", href=True):
        href = str(link.get("href", "")).strip()
        if not href or href.lower().startswith(("javascript:", "mailto:", "#")):
            continue
        abs_url = urljoin(base_url, href)
        parsed = urlsplit(abs_url)
        path_lower = parsed.path.lower()
        query_lower = parsed.query.lower()

        is_office_doc = any(path_lower.endswith(ext) for ext in ATTACHMENT_EXTENSIONS)
        is_download_endpoint = any(
            marker in path_lower or marker in query_lower
            for marker in ("download.jsp", "downloadfile", "download.asp", "attachment")
        )
        if not (is_office_doc or is_download_endpoint):
            continue

        norm = normalize_url(abs_url)
        if norm in seen:
            continue
        seen.add(norm)
        name = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
        if not name:
            name = parsed.path.rsplit("/", 1)[-1] or "附件"
        attachments.append(Attachment(name=name, url=abs_url))

    return attachments


class BaseCollector(ABC):
    """增量采集器基类，内置 Watermark Catch-up 水位线翻页回溯逻辑。"""

    source_id: str = "base"

    def __init__(
        self,
        source_config: dict[str, Any],
        http_client: httpx.Client | None = None,
    ) -> None:
        self.source_config = source_config
        self.source_name = str(source_config.get("name", self.source_id))
        self.base_url = str(source_config.get("base_url", ""))
        self.default_max_pages = int(source_config.get("max_pages", 3))
        self.timeout = float(source_config.get("timeout", 15))
        self.headers = dict(source_config.get("headers", {}))
        self._client = http_client
        self._owns_client = http_client is None

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            # 默认 trust_env=False 直连国内高校/官方接口，防止系统梯子代理劫持导致超时或丢失校园网内网 IP；
            # 仅当用户显式配置 HTTP_PROXY_COLLECTOR 时才走该专用代理。
            explicit_proxy = os.getenv("HTTP_PROXY_COLLECTOR", "").strip() or None
            client_kwargs: dict[str, Any] = {
                "timeout": self.timeout,
                "headers": self.headers,
                "follow_redirects": True,
                "trust_env": False,
            }
            if explicit_proxy:
                client_kwargs["proxy"] = explicit_proxy
            self._client = httpx.Client(**client_kwargs)
            self._owns_client = True
        return self._client

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> "BaseCollector":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:  # type: ignore[no-untyped-def]
        self.close()

    def get_channels(self) -> list[dict[str, Any]]:
        """返回需遍历的子栏目列表，无子栏目时返回单元素默认列表。"""
        channels = self.source_config.get("channels")
        if isinstance(channels, list) and channels:
            return channels
        return [{"name": ""}]

    @abstractmethod
    def fetch_list_page(
        self,
        page: int,
        channel_cfg: dict[str, Any],
        next_url: str | None = None,
    ) -> ListPageResult:
        """抓取指定栏目的第 page 页列表。"""

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        """拉取详情页正文与附件（仅在 L1+L2 放行后按需调用）。"""
        return notice

    def fetch_incremental(
        self,
        existing_url_hashes: set[str] | None = None,
        max_pages: int | None = None,
    ) -> CollectorResult:
        """执行水位线增量回溯翻页（Watermark Catch-up）。

        逐页拉取列表直到满足以下任一条件：
        1. 遇到已存在于数据库中的非置顶 URL 水位线；
        2. 达到该信源的最大回溯页数 `max_pages`；
        3. 列表页已无下一页或返回空数据。
        """
        known_hashes = existing_url_hashes or set()
        effective_max_pages = max(1, int(max_pages or self.default_max_pages))

        result = CollectorResult(
            source_id=self.source_id,
            source_name=self.source_name,
            status="ok",
        )
        seen_in_run: set[str] = set()

        try:
            for channel_cfg in self.get_channels():
                next_url: str | None = None
                for page in range(1, effective_max_pages + 1):
                    page_res = self.fetch_list_page(
                        page=page,
                        channel_cfg=channel_cfg,
                        next_url=next_url,
                    )
                    result.pages_fetched += 1
                    if not page_res.items:
                        break

                    hit_watermark = False
                    for item in page_res.items:
                        is_pinned = bool(item.extra_meta.get("is_pinned", False))
                        if result.watermark_url is None and not is_pinned and item.url:
                            result.watermark_url = item.url
                            result.watermark_published_at = item.published_at or None

                        if item.url_hash in known_hashes:
                            result.skipped_existing += 1
                            if is_pinned:
                                # 置顶帖常年位于首页顶部，不应阻断正常新通知回溯
                                continue
                            hit_watermark = True
                            result.stopped_by_watermark = True
                            break

                        if item.url_hash in seen_in_run:
                            continue
                        seen_in_run.add(item.url_hash)
                        result.notices.append(item)

                    if hit_watermark or not page_res.has_next:
                        break
                    next_url = page_res.next_url

            if result.watermark_url is None and result.notices:
                result.watermark_url = result.notices[0].url
                result.watermark_published_at = result.notices[0].published_at or None

        except SourceAuthExpiredError as exc:
            result.status = "auth_expired"
            result.error_message = str(exc)
            logger.warning("[%s] 鉴权/登录态失效: %s", self.source_id, exc)
        except SourceRateLimitedError as exc:
            result.status = "rate_limited"
            result.error_message = str(exc)
            logger.warning("[%s] 触发平台频控冷却: %s", self.source_id, exc)
        except (
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.NetworkError,
            OSError,
        ) as exc:
            result.status = "offline"
            result.error_message = f"网络连接超时或不可达: {exc}"
            logger.warning("[%s] 离线降级跳过: %s", self.source_id, exc)
        except Exception as exc:
            result.status = "error"
            result.error_message = f"采集异常: {exc}"
            logger.exception("[%s] 采集发生异常", self.source_id)

        return result
