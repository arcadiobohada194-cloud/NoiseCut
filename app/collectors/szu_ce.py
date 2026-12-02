"""深圳大学土木与交通工程学院官网 (ce.szu.edu.cn) 增量采集器。

核心特性：
- 适配博达站群（VSB）静态 `.htm` 页面结构，支持多栏目（通知公告、参赛信息、学生工作等）；
- 自动解析相对路径并归一化为绝对 URL；
- 自动发现 VSB 下一页链接实现增量回溯；
- 提取正文与 `.pdf/.doc/.docx/.xls/.xlsx/.zip` 及 `download.jsp` 办公文档附件直链。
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
)

logger = logging.getLogger(__name__)

NAV_LINK_TEXTS = {"首页", "上页", "上一页", "下页", "下一页", "尾页", "末页", "更多", "more"}


class SzuCeCollector(BaseCollector):
    """深大土木与交通工程学院官网采集器。"""

    source_id = "szu_ce"

    def __init__(
        self,
        source_config: dict[str, Any],
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(source_config, http_client=http_client)

    def fetch_list_page(
        self,
        page: int,
        channel_cfg: dict[str, Any],
        next_url: str | None = None,
    ) -> ListPageResult:
        channel_name = str(channel_cfg.get("name", "通知公告"))
        target_url = next_url or str(channel_cfg.get("url") or self.base_url)
        response = self.client.get(target_url)
        if response.status_code == 404:
            logger.warning("[%s] 栏目 %s 返回 404，跳过该栏目: %s", self.source_id, channel_name, target_url)
            return ListPageResult(items=[], has_next=False)
        response.raise_for_status()
        response.encoding = response.encoding or "utf-8"
        html = response.text
        return self._parse_list_html(html, str(response.url), channel_name)

    def _parse_list_html(
        self, html: str, page_url: str, channel_name: str
    ) -> ListPageResult:
        soup = BeautifulSoup(html, "lxml")
        items: list[FetchedNotice] = []
        seen_urls: set[str] = set()

        # 优先定位列表主体容器，若无显式标识则扫描全部 li / tr
        containers = soup.select(
            ".list, .news-list, .notice-list, .main-list, ul.list-box, div.list_box, table.winstyle"
        )
        search_root = containers[0] if containers else soup

        candidates = search_root.find_all(["li", "tr"])
        for node in candidates:
            link = node.find("a", href=True)
            if link is None:
                continue
            href = str(link.get("href", "")).strip()
            if not href or href.lower().startswith(("javascript:", "#", "mailto:")):
                continue

            title, snippet = extract_title_and_snippet_from_link(link)
            if not title or title.lower() in NAV_LINK_TEXTS or len(title) < 4:
                continue

            # 仅保留深大域名下的真实文章详情页（VSB 文章固定位于 /info/xxxx/xxxx.htm），过滤导航菜单与底部外校友链
            abs_url = urljoin(page_url, href)
            abs_lower = abs_url.lower()
            if "szu.edu.cn" not in abs_lower:
                continue
            if "/info/" not in abs_lower and "content" not in abs_lower:
                continue
            if abs_url in seen_urls or abs_url.rstrip("/") == page_url.rstrip("/"):
                continue
            seen_urls.add(abs_url)

            published_at = extract_date_str(node.get_text(" ", strip=True))
            is_pinned = "[置顶]" in title or "【置顶】" in title or "置顶" in node.get_text(" ", strip=True)

            items.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=channel_name,
                    department="土木与交通工程学院",
                    title=title,
                    url=abs_url,
                    published_at=published_at,
                    summary_snippet=snippet,
                    extra_meta={"is_pinned": is_pinned},
                )
            )

        next_link = (
            soup.select_one("a.Next, a.p_next, a.next")
            or soup.find("a", string=re.compile(r"下页|下一页|Next", re.IGNORECASE))
        )
        next_href = str(next_link.get("href", "")).strip() if next_link else ""
        has_next = bool(
            next_href
            and not next_href.lower().startswith(("javascript:", "#"))
            and "disabled" not in " ".join(next_link.get("class", [])).lower()
        )
        resolved_next = urljoin(page_url, next_href) if has_next else None

        return ListPageResult(items=items, has_next=has_next, next_url=resolved_next)

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        if notice.content_text:
            return notice
        try:
            response = self.client.get(notice.url)
            response.raise_for_status()
            response.encoding = response.encoding or "utf-8"
        except Exception as exc:
            logger.warning("[%s] 拉取详情失败 (%s): %s", self.source_id, notice.url, exc)
            return notice

        soup = BeautifulSoup(response.text, "lxml")
        content_node = soup.select_one(
            "#vsb_content, #vsb_content_2, .v_news_content, .article-content, .news-content, article"
        )
        target_node = content_node or soup.body or soup
        notice.content_html = str(target_node)
        notice.content_text = clean_html_to_text(target_node)
        notice.attachments = extract_attachments_from_soup(soup, str(response.url))
        return notice
