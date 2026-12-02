"""中国研究生创新实践系列大赛（研创网 cpipc.acge.org.cn）增量采集器。

核心特性：
- 同时兼容 JSON 接口（含分页与降级）及研创网真实多赛道 HTML 公告列表（`/pw/notice/list/{page}`、
  `/cw/contestNews/list/{track_id}/{page}`）；
- 自动规范研创网特有的相对路径（`pw/notice/detail/...`、`cw/contestNews/detail/...`）与
  `DD YYYY-MM` 日期前缀格式；
- 自动识别重点理工赛道标签（智慧城市、数学建模、人工智能、能源装备、工程建造、机器人等）。
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from app.collectors.base import (
    BaseCollector,
    FetchedNotice,
    ListPageResult,
    clean_html_to_text,
    extract_attachments_from_soup,
    extract_date_str,
    extract_title_and_snippet_from_link,
    split_glued_title,
)

logger = logging.getLogger(__name__)

# 研创网列表常见日期前缀：如 "02 2026-09 第12届..." 或 "21 2026-05 2026年度..."
CPIPC_DAY_YM_RE = re.compile(r"(?:^|\s)(\d{1,2})\s+(20\d{2})-(\d{1,2})(?:\s|$)")
CPIPC_PREFIX_STRIP_RE = re.compile(
    r"^(?:当届\s+)?(?:\d{1,2}\s+20\d{2}-\d{1,2}\s+)?|(?:\s+20\d{2}-\d{1,2}-\d{1,2})?(?:\s+置顶)?$"
)


def _extract_cpipc_date(text: str) -> str:
    standard = extract_date_str(text)
    if standard:
        return standard
    m = CPIPC_DAY_YM_RE.search(text or "")
    if m:
        day, year, month = m.groups()
        try:
            return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        except ValueError:
            pass
    return ""


def _clean_cpipc_title(raw_title: str) -> str:
    clean_t, _ = split_glued_title(raw_title)
    return clean_t


class CpipcCollector(BaseCollector):
    """中国研究生创新实践系列大赛（研创网）采集器。"""

    source_id = "cpipc"

    def __init__(
        self,
        source_config: dict[str, Any],
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(source_config, http_client=http_client)
        self.api_url = str(
            source_config.get("api_url", "https://cpipc.acge.org.cn/cw/hp/1")
        )
        self.fallback_html_url = str(
            source_config.get("fallback_html_url", self.base_url or "https://cpipc.acge.org.cn/")
        )
        self.page_size = int(source_config.get("page_size", 20))
        self.focus_tracks: list[str] = list(source_config.get("focus_tracks", []))

    def _match_focus_tracks(self, text: str) -> list[str]:
        return [track for track in self.focus_tracks if track and track in text]

    def fetch_list_page(
        self,
        page: int,
        channel_cfg: dict[str, Any],
        next_url: str | None = None,
    ) -> ListPageResult:
        url_template = str(channel_cfg.get("url_template") or "").strip()
        channel_name = str(channel_cfg.get("name") or "").strip()

        if url_template:
            target_url = next_url or url_template.format(page=page)
            response = self.client.get(target_url)
            if response.status_code == 404:
                return ListPageResult(items=[], has_next=False)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            if "json" in content_type or response.text.lstrip().startswith(("{", "[")):
                return self._parse_json_list(response.json(), page)
            page_res = self._parse_html_list(
                response.text, str(response.url), channel_name=channel_name
            )
            page_res.has_next = bool(page_res.items) and (page < self.default_max_pages)
            return page_res

        params = {
            "page": page,
            "pageSize": self.page_size,
        }
        try:
            response = self.client.get(
                next_url or self.api_url, params=None if next_url else params
            )
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            text_stripped = response.text.lstrip()
            if "json" in content_type or text_stripped.startswith(("{", "[")):
                payload = response.json()
                return self._parse_json_list(payload, page)
            return self._parse_html_list(
                response.text, str(response.url), channel_name=channel_name
            )
        except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError, OSError):
            raise
        except Exception as exc:
            logger.warning(
                "[%s] 接口解析失败，尝试 HTML 降级抓取 (%s): %s",
                self.source_id,
                self.fallback_html_url,
                exc,
            )
            fallback_resp = self.client.get(self.fallback_html_url)
            fallback_resp.raise_for_status()
            return self._parse_html_list(
                fallback_resp.text, str(fallback_resp.url), channel_name=channel_name
            )

    def _parse_json_list(self, payload: Any, page: int) -> ListPageResult:
        records: list[dict[str, Any]] = []
        has_next = False

        if isinstance(payload, list):
            records = [item for item in payload if isinstance(item, dict)]
        elif isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, dict):
                raw_list = (
                    data.get("records")
                    or data.get("list")
                    or data.get("rows")
                    or data.get("items")
                    or []
                )
                if isinstance(raw_list, list):
                    records = [item for item in raw_list if isinstance(item, dict)]
                pages = data.get("pages") or data.get("totalPages")
                total = data.get("total")
                if data.get("hasNext") is not None:
                    has_next = bool(data.get("hasNext"))
                elif isinstance(pages, int):
                    has_next = page < pages
                elif isinstance(total, int):
                    has_next = (page * self.page_size) < total
            elif isinstance(data, list):
                records = [item for item in data if isinstance(item, dict)]
            else:
                raw_list = payload.get("rows") or payload.get("list") or payload.get("records") or []
                if isinstance(raw_list, list):
                    records = [item for item in raw_list if isinstance(item, dict)]
                total = payload.get("total")
                if isinstance(total, int):
                    has_next = (page * self.page_size) < total

        items: list[FetchedNotice] = []
        for rec in records:
            title = str(
                rec.get("title") or rec.get("noticeTitle") or rec.get("name") or ""
            ).strip()
            if not title:
                continue

            raw_url = str(
                rec.get("url")
                or rec.get("detailUrl")
                or rec.get("link")
                or ""
            ).strip()
            if not raw_url:
                item_id = rec.get("id") or rec.get("noticeId") or rec.get("articleId")
                if item_id is not None:
                    raw_url = f"cw/detail/{item_id}"
            if not raw_url:
                continue
            abs_url = urljoin(self.base_url, raw_url)

            published_raw = str(
                rec.get("publishTime")
                or rec.get("publishedAt")
                or rec.get("createTime")
                or rec.get("date")
                or ""
            )
            published_at = extract_date_str(published_raw) or published_raw[:10]
            summary = str(rec.get("summary") or rec.get("brief") or rec.get("digest") or "").strip()
            content_html = str(rec.get("content") or rec.get("contentHtml") or "").strip()
            content_text = clean_html_to_text(content_html) if content_html else ""
            raw_channel = str(
                rec.get("categoryName") or rec.get("competitionName") or rec.get("channel") or "研创网资讯"
            ).strip()

            matched_tracks = self._match_focus_tracks(f"{title} {raw_channel} {summary}")
            channel_label = raw_channel
            if matched_tracks and matched_tracks[0] not in channel_label:
                channel_label = f"{raw_channel}|{matched_tracks[0]}"

            items.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=channel_label,
                    department="中国研究生创新实践系列大赛组委会",
                    title=title,
                    url=abs_url,
                    published_at=published_at,
                    summary_snippet=summary,
                    content_text=content_text,
                    content_html=content_html,
                    extra_meta={
                        "matched_tracks": matched_tracks,
                        "is_pinned": bool(rec.get("isTop") or rec.get("pinned")),
                    },
                )
            )

        return ListPageResult(items=items, has_next=has_next)

    def _resolve_cpipc_href(self, href: str, page_url: str) -> str:
        """研创网页面内 `pw/...`、`cw/...` 相对路径以站点根域名为基准。"""
        cleaned = (href or "").strip()
        if cleaned.startswith(("pw/", "cw/")):
            return urljoin(self.base_url or "https://cpipc.acge.org.cn/", "/" + cleaned)
        return urljoin(page_url, cleaned)

    def _parse_html_list(
        self, html: str, page_url: str, *, channel_name: str = ""
    ) -> ListPageResult:
        soup = BeautifulSoup(html, "lxml")
        items: list[FetchedNotice] = []
        seen_urls: set[str] = set()

        # 优先精确匹配详情链接（/detail/），避免把顶部赛事导航目录误抓为通知
        detail_links = [
            a for a in soup.find_all("a", href=True)
            if "/detail/" in str(a.get("href", "")).lower()
            and "contestprevious" not in str(a.get("href", "")).lower()
        ]

        if detail_links:
            for link in detail_links:
                href = str(link.get("href", "")).strip()
                abs_url = self._resolve_cpipc_href(href, page_url)
                if abs_url in seen_urls:
                    continue

                raw_text = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
                parent_text = (
                    re.sub(r"\s+", " ", link.parent.get_text(" ", strip=True))
                    if link.parent
                    else raw_text
                )
                title, snippet = extract_title_and_snippet_from_link(link)
                if len(title) < 6:
                    continue
                seen_urls.add(abs_url)

                published_at = _extract_cpipc_date(raw_text) or _extract_cpipc_date(parent_text)
                is_pinned = "置顶" in raw_text or "置顶" in parent_text
                matched_tracks = self._match_focus_tracks(f"{title} {channel_name}")
                base_ch = channel_name or "研创网资讯"
                channel_label = (
                    f"{base_ch}|{matched_tracks[0]}"
                    if matched_tracks and matched_tracks[0] not in base_ch
                    else base_ch
                )
                items.append(
                    FetchedNotice(
                        source_id=self.source_id,
                        channel=channel_label,
                        department="中国研究生创新实践系列大赛组委会",
                        title=title,
                        url=abs_url,
                        published_at=published_at,
                        summary_snippet=snippet,
                        extra_meta={"matched_tracks": matched_tracks, "is_pinned": is_pinned},
                    )
                )
            return ListPageResult(items=items, has_next=False)

        # 通用兜底解析（供无 /detail/ 路径的页面/单测使用）
        for node in soup.find_all(["li", "tr", "div"]):
            if node.name == "div" and not any(
                cls in " ".join(node.get("class", [])).lower()
                for cls in ("notice", "news", "article", "item")
            ):
                continue
            link = node.find("a", href=True)
            if link is None:
                continue
            href = str(link.get("href", "")).strip()
            if not href or href.lower().startswith(("javascript:", "#")):
                continue
            title, snippet = extract_title_and_snippet_from_link(link)
            if len(title) < 6:
                continue
            abs_url = self._resolve_cpipc_href(href, page_url)
            if abs_url in seen_urls:
                continue
            seen_urls.add(abs_url)

            published_at = _extract_cpipc_date(node.get_text(" ", strip=True))
            matched_tracks = self._match_focus_tracks(f"{title} {channel_name}")
            base_ch = channel_name or "研创网资讯"
            channel_label = (
                f"{base_ch}|{matched_tracks[0]}"
                if matched_tracks and matched_tracks[0] not in base_ch
                else base_ch
            )
            items.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=channel_label,
                    department="中国研究生创新实践系列大赛组委会",
                    title=title,
                    url=abs_url,
                    published_at=published_at,
                    summary_snippet=snippet,
                    extra_meta={"matched_tracks": matched_tracks},
                )
            )

        return ListPageResult(items=items, has_next=False)

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        if notice.content_text:
            return notice
        try:
            response = self.client.get(notice.url)
            response.raise_for_status()
        except Exception as exc:
            logger.warning("[%s] 拉取详情失败 (%s): %s", self.source_id, notice.url, exc)
            return notice

        content_type = response.headers.get("content-type", "").lower()
        if "json" in content_type or response.text.lstrip().startswith("{"):
            try:
                data = response.json()
                body = data.get("data", data) if isinstance(data, dict) else {}
                if isinstance(body, dict):
                    raw_html = str(body.get("content") or body.get("contentHtml") or "")
                    if raw_html:
                        notice.content_html = raw_html
                        notice.content_text = clean_html_to_text(raw_html)
                        notice.attachments = extract_attachments_from_soup(
                            BeautifulSoup(raw_html, "lxml"), notice.url
                        )
                        return notice
            except Exception:
                pass

        soup = BeautifulSoup(response.text, "lxml")
        content_node = soup.select_one(
            ".article-content, .detail-content, .notice-content, .news-detail, .content, #content, article"
        )
        target = content_node or soup.body or soup
        notice.content_html = str(target)
        notice.content_text = clean_html_to_text(target)
        notice.attachments = extract_attachments_from_soup(soup, str(response.url))
        return notice
