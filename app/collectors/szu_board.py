"""深圳大学校园公文通 (www1.szu.edu.cn/board/) 增量采集器。

核心特性：
- 兼容 GB2312 / GBK / GB18030 / UTF-8 自动解码，杜绝老旧 ASP 页面乱码与生僻字丢失；
- 解析公文列表中的栏目、发文单位、标题、view.asp 链接、置顶标记与发布日期；
- 校外非校园网环境下连接超时/被拒时，优雅降级返回 `offline` 状态，绝不阻塞其余信源。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from app.collectors.base import (
    BaseCollector,
    FetchedNotice,
    ListPageResult,
    SourceAuthExpiredError,
    clean_html_to_text,
    extract_attachments_from_soup,
    extract_date_str,
)
from app.collectors.szu_auth import (
    build_httpx_cookies_from_state,
    get_szu_auth_state_path,
    save_httpx_cookies_to_state,
)

logger = logging.getLogger(__name__)
DEFAULT_SZU_AUTH_STATE_PATH = get_szu_auth_state_path(Path(__file__).resolve().parent.parent.parent)

META_CHARSET_RE = re.compile(
    rb"charset\s*=\s*['\"]?\s*([a-zA-Z0-9_-]+)", re.IGNORECASE
)


def decode_szu_bytes(raw: bytes, content_type: str = "") -> str:
    """安全解码公文通字节流，优先兼容 gb18030 与 utf-8。"""
    if not raw:
        return ""

    declared = ""
    ct_match = re.search(r"charset=([a-zA-Z0-9_-]+)", content_type or "", re.IGNORECASE)
    if ct_match:
        declared = ct_match.group(1).lower()
    else:
        meta_match = META_CHARSET_RE.search(raw[:4096])
        if meta_match:
            declared = meta_match.group(1).decode("ascii", errors="ignore").lower()

    if declared in ("gb2312", "gbk", "gb18030", "x-gbk"):
        try:
            return raw.decode("gb18030")
        except UnicodeDecodeError:
            return raw.decode("gb18030", errors="replace")

    if declared in ("utf-8", "utf8"):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("gb18030", errors="replace")

    # 未显式声明编码：先尝试严格 UTF-8，不合法则使用 GB18030
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("gb18030")
        except UnicodeDecodeError:
            return raw.decode("gb18030", errors="replace")


class SzuBoardCollector(BaseCollector):
    """深圳大学校园公文通采集器。"""

    source_id = "szu_board"

    def __init__(
        self,
        source_config: dict[str, Any],
        http_client: httpx.Client | None = None,
        *,
        auth_state_path: Path | None = None,
    ) -> None:
        super().__init__(source_config, http_client=http_client)
        self.list_url = str(
            source_config.get("list_url", "https://www1.szu.edu.cn/board/infolist.asp")
        )
        # 仅在自有客户端或显式指定路径时启用持久化多域状态，避免离线单测误读宿主真实状态文件
        self.auth_state_path: Path | None = (
            auth_state_path
            if auth_state_path is not None
            else (DEFAULT_SZU_AUTH_STATE_PATH if self._owns_client else None)
        )
        self._using_auth_state_jar: bool = False
        if self._client is not None and self.auth_state_path is not None:
            self._attach_auth_state_to_client(self._client)

    def _attach_auth_state_to_client(self, client: httpx.Client) -> None:
        if self.auth_state_path is None:
            return
        jar = build_httpx_cookies_from_state(self.auth_state_path)
        if jar is None:
            return
        # 移除旧的静态 Cookie 请求头，防止覆盖跨域名 CookieJar 与 Set-Cookie 自动续签
        for header_key in list(client.headers.keys()):
            if header_key.lower() == "cookie":
                del client.headers[header_key]
        for ck in jar.jar:
            client.cookies.set(
                name=ck.name,
                value=ck.value or "",
                domain=ck.domain,
                path=ck.path or "/",
            )
        self._using_auth_state_jar = True

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            explicit_proxy = os.getenv("HTTP_PROXY_COLLECTOR", "").strip() or None
            headers = dict(self.headers)
            jar = (
                build_httpx_cookies_from_state(self.auth_state_path)
                if self.auth_state_path is not None
                else None
            )
            if jar is not None:
                # 持久化多域 CookieJar 生效时剥离 .env 旧静态 Cookie 头
                headers = {k: v for k, v in headers.items() if k.lower() != "cookie"}
                self._using_auth_state_jar = True

            client_kwargs: dict[str, Any] = {
                "timeout": self.timeout,
                "headers": headers,
                "follow_redirects": True,
                "trust_env": False,
            }
            if jar is not None:
                client_kwargs["cookies"] = jar
            if explicit_proxy:
                client_kwargs["proxy"] = explicit_proxy
            self._client = httpx.Client(**client_kwargs)
            self._owns_client = True
        return self._client

    def fetch_list_page(
        self,
        page: int,
        channel_cfg: dict[str, Any],
        next_url: str | None = None,
    ) -> ListPageResult:
        if next_url:
            target_url = next_url
            params = None
        else:
            target_url = str(channel_cfg.get("url") or self.list_url)
            params = dict(channel_cfg.get("params", {}))
            if page > 1:
                params["page"] = page

        response = self.client.get(target_url, params=params)
        response.raise_for_status()
        final_url = str(response.url)
        html = decode_szu_bytes(
            response.content, response.headers.get("content-type", "")
        )
        if "authserver.szu.edu.cn" in final_url.lower() or "统一身份认证平台" in html[:4000]:
            if self._using_auth_state_jar or self.headers.get("Cookie"):
                raise SourceAuthExpiredError(
                    "深大公文通会话已过期（7天 CASTGC 或 Cookie 已失效），请点击看板顶部「🔑 扫码续期」重新登录"
                )
            raise httpx.ConnectError(
                "深大公文通当前触发统一身份认证（CAS）拦截，请连接校园网内网或点击看板「🔑 扫码续期」完成登录"
            )

        # 若触发 CASTGC 自动单点换票后被默认导回了 /board/ 首页而非请求的 infolist.asp，立即携新会话重拉完整列表
        if (
            "infolist.asp" in target_url.lower()
            and "infolist.asp" not in final_url.lower()
            and "/board" in final_url.lower()
        ):
            response = self.client.get(target_url, params=params)
            response.raise_for_status()
            final_url = str(response.url)
            html = decode_szu_bytes(
                response.content, response.headers.get("content-type", "")
            )

        # 请求成功后将最新换发的多域 Cookie（含新 ASPSESSIONID 与保留的 CASTGC）回写磁盘
        if self._using_auth_state_jar and self.auth_state_path is not None:
            try:
                save_httpx_cookies_to_state(self.auth_state_path, self.client.cookies)
            except Exception as exc:
                logger.warning("[%s] 回写多域会话状态失败: %s", self.source_id, exc)

        return self._parse_list_html(html, final_url)

    def _parse_list_html(self, html: str, page_url: str) -> ListPageResult:
        soup = BeautifulSoup(html, "lxml")
        items: list[FetchedNotice] = []
        seen_urls: set[str] = set()

        for row in soup.find_all("tr"):
            # 跳过外层布局 <tr>，仅解析包含公文行的叶子 <tr>，避免把整张表的首条链接错配到外层单元格
            if row.find("table") is not None:
                continue
            link = row.find("a", href=re.compile(r"view\.asp\?id=\d+", re.IGNORECASE))
            if link is None:
                continue
            href = str(link.get("href", "")).strip()
            abs_url = urljoin(page_url, href)
            # 仅保留 /board/ 目录下的真实公文详情页，排除顶部站内导航（如 /view.asp?id=12 教师事务）
            if "/board/view.asp" not in abs_url.lower():
                continue
            if abs_url in seen_urls:
                continue
            seen_urls.add(abs_url)

            raw_title = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
            if not raw_title:
                continue

            cells = row.find_all("td", recursive=False) or row.find_all("td")
            cell_texts = [
                re.sub(r"\s+", " ", cell.get_text(" ", strip=True)) for cell in cells
            ]

            title_idx = -1
            for idx, cell in enumerate(cells):
                if cell.find("a", href=re.compile(r"view\.asp\?id=\d+", re.IGNORECASE)):
                    title_idx = idx
                    break

            channel = ""
            department = ""
            published_at = ""

            if title_idx >= 2:
                # 典型结构：[序号, 类别, 发文单位, 标题, 附件, 日期]
                department = cell_texts[title_idx - 1]
                prev_text = cell_texts[title_idx - 2]
                if not prev_text.isdigit():
                    channel = prev_text
                elif title_idx >= 3:
                    channel = cell_texts[title_idx - 3]
            elif title_idx == 1:
                if not cell_texts[0].isdigit():
                    department = cell_texts[0]

            for text in reversed(cell_texts):
                parsed_date = extract_date_str(text)
                if parsed_date:
                    published_at = parsed_date
                    break

            title_cell_text = cell_texts[title_idx] if 0 <= title_idx < len(cell_texts) else raw_title
            row_html_lower = str(row).lower()
            is_pinned = (
                "|置顶|" in title_cell_text
                or "[置顶]" in title_cell_text
                or "【置顶】" in title_cell_text
                or "置顶" in " ".join(cell_texts[: max(1, title_idx)])
                or "top.gif" in row_html_lower
                or 'data-pinned="true"' in row_html_lower
            )
            title = re.sub(r"^(?:\|置顶\||\[置顶\]|【置顶】)\s*", "", raw_title).strip()
            if not title:
                continue

            items.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=channel,
                    department=department,
                    title=title,
                    url=abs_url,
                    published_at=published_at,
                    extra_meta={"is_pinned": is_pinned},
                )
            )

        next_link = None
        for cand in soup.find_all("a", href=True):
            cand_text = re.sub(r"\s+", " ", cand.get_text(" ", strip=True))
            cand_href = str(cand.get("href", "")).strip()
            if (
                len(cand_text) <= 12
                and re.fullmatch(r"(?:下一页|下页|Next|Next\s*Page|>+)", cand_text, re.IGNORECASE)
                and "view.asp" not in cand_href.lower()
                and not cand_href.lower().startswith(("javascript:", "#"))
            ):
                next_link = cand
                break

        next_href = str(next_link.get("href", "")).strip() if next_link else ""
        has_next = bool(next_href)
        resolved_next = urljoin(page_url, next_href) if has_next else None

        return ListPageResult(items=items, has_next=has_next, next_url=resolved_next)

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        if notice.content_text:
            return notice
        try:
            response = self.client.get(notice.url)
            response.raise_for_status()
        except Exception as exc:
            logger.warning("[%s] 拉取详情失败 (%s): %s", self.source_id, notice.url, exc)
            return notice

        html = decode_szu_bytes(
            response.content, response.headers.get("content-type", "")
        )
        soup = BeautifulSoup(html, "lxml")

        # 优先查找显式正文容器，否则回退到最长的表格内容区
        content_node = (
            soup.select_one("#content, .content, #article_content, .article_content, td.content")
        )
        if content_node is None:
            candidates = [
                td for td in soup.find_all("td") if len(td.get_text(strip=True)) >= 40
            ]
            if candidates:
                # 选取不含嵌套大表格的最深正文单元格
                leaf_candidates = [
                    td for td in candidates if td.find("table") is None
                ] or candidates
                content_node = max(leaf_candidates, key=lambda el: len(el.get_text(strip=True)))

        target_node = content_node or soup.body or soup
        notice.content_html = str(target_node)
        notice.content_text = clean_html_to_text(target_node)
        notice.attachments = extract_attachments_from_soup(soup, str(response.url))
        return notice
