"""微信公众号采集器（三模式：外部 RSS/Atom/JSON Feed + 官方微信读书直连 + 微信公众平台原生直抓）。

优先级顺序：
1. 外部有效 RSS/Atom/JSON Feed（配置 `WECHAT_RSS_URLS`）；
2. 官方微信读书直连模式（`weread.qq.com`，零第三方中转，通过看板「🔑 扫码登录」保存 `data/weread_auth_state.json` 后自动启用）；
3. 微信公众平台后台原生直抓模式（配置 `WECHAT_MP_TOKEN` 与 `WECHAT_MP_COOKIE`）。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import feedparser
import httpx
from bs4 import BeautifulSoup

from app.collectors.base import (
    BaseCollector,
    CollectorResult,
    FetchedNotice,
    ListPageResult,
    SourceAuthExpiredError,
    SourceRateLimitedError,
    clean_html_to_text,
    extract_date_str,
)
from app.collectors.weread_auth import (
    BUILTIN_ACCOUNT_FAKEIDS,
    build_weread_cookie_header_and_meta,
    fakeid_to_weread_book_id,
    get_weread_auth_state_path,
)

logger = logging.getLogger(__name__)

DEFAULT_AUTH_MARKERS = (
    "登录失效",
    "请重新登录",
    "扫码登录",
    "token expired",
    "invalid token",
    "invalid session",
    "unauthorized",
    "cookie expired",
)

MP_AUTH_EXPIRED_RETS = {200003, 200040}
MP_RATE_LIMIT_RET = 200013
MP_SEARCHBIZ_URL = "https://mp.weixin.qq.com/cgi-bin/searchbiz"
MP_APPMSGPUBLISH_URL = "https://mp.weixin.qq.com/cgi-bin/appmsgpublish"
MP_APPMSG_LIST_EX_URL = "https://mp.weixin.qq.com/cgi-bin/appmsg"
MP_FAKEID_CACHE_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "mp_fakeid_cache.json"
MP_RATE_LIMIT_COOLDOWN_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "mp_rate_limit_state.json"
MP_RATE_LIMIT_COOLDOWN_SECONDS = 30 * 60

WEREAD_WEB_MP_ARTICLES_URL = "https://weread.qq.com/web/mp/articles"
WEREAD_API_BOOK_ARTICLES_URL = "https://i.weread.qq.com/book/articles"
WEREAD_AUTH_EXPIRED_ERRCODES = {-2010, -2012, -2013}
WEREAD_EMPTY_GUIDANCE = (
    "该公众号暂未被微信读书收录或暂无公开历史文章，建议在手机微信任意打开一篇该号文章后"
    "点击右上角选择【在微信读书中打开】一次即可激活，或直接查看已接入的土木教育基金会官网通知"
)


class WechatRssCollector(BaseCollector):
    """微信公众号采集器（支持外部 RSS、官方微信读书直连与公众平台原生直抓）。"""

    source_id = "wechat_rss"

    def __init__(
        self,
        source_config: dict[str, Any],
        http_client: httpx.Client | None = None,
        weread_state_path: Path | None = None,
    ) -> None:
        super().__init__(source_config, http_client=http_client)
        self.feeds: list[dict[str, Any]] = list(source_config.get("feeds", []))
        self.token: str = str(source_config.get("token", "")).strip()
        self.mp_token: str = str(source_config.get("mp_token", "")).strip()
        self.mp_cookie: str = str(source_config.get("mp_cookie", "")).strip()
        raw_accounts = source_config.get("mp_accounts") or ["深大土木与交通工程学院校友会"]
        self.mp_accounts: list[str] = [
            str(acc).strip() for acc in raw_accounts if str(acc).strip()
        ]
        raw_book_ids = source_config.get("weread_book_ids") or []
        self.weread_book_ids: list[str] = [
            str(bid).strip() for bid in raw_book_ids if str(bid).strip()
        ]
        if weread_state_path is not None:
            self.weread_state_path: Path | None = Path(weread_state_path)
        elif self._owns_client:
            self.weread_state_path = get_weread_auth_state_path(
                Path(__file__).resolve().parent.parent.parent
            )
        else:
            self.weread_state_path = None
        self.auth_markers: tuple[str, ...] = tuple(
            str(m).lower()
            for m in source_config.get("auth_error_markers", DEFAULT_AUTH_MARKERS)
        )
        self._weread_direct_used = False
        self._weread_direct_empty = False

    @property
    def mp_native_enabled(self) -> bool:
        return bool(self.mp_token and self.mp_cookie and self.mp_accounts)

    def _get_weread_auth(self) -> tuple[str, dict[str, str]]:
        if self.weread_state_path is None or not self.weread_state_path.exists():
            return "", {}
        return build_weread_cookie_header_and_meta(self.weread_state_path)

    def _resolve_weread_targets(self) -> list[tuple[str, str]]:
        """解析要直连抓取的 `(公众号名称, MP_WXS_bookId)` 列表。"""
        targets: list[tuple[str, str]] = []
        seen_ids: set[str] = set()

        for raw_bid in self.weread_book_ids:
            book_id = fakeid_to_weread_book_id(raw_bid) or raw_bid
            if book_id and book_id not in seen_ids:
                seen_ids.add(book_id)
                targets.append((book_id, book_id))

        for acc_name in self.mp_accounts:
            fakeid = BUILTIN_ACCOUNT_FAKEIDS.get(acc_name, "")
            nickname = acc_name
            if not fakeid:
                cached = self._load_cached_fakeid(acc_name)
                if cached:
                    fakeid, nickname = cached
            book_id = fakeid_to_weread_book_id(fakeid)
            if book_id and book_id not in seen_ids:
                seen_ids.add(book_id)
                targets.append((nickname, book_id))
        return targets

    @property
    def weread_direct_enabled(self) -> bool:
        cookie_header, kv = self._get_weread_auth()
        if not (cookie_header and kv.get("wr_vid") and kv.get("wr_skey")):
            return False
        return bool(self._resolve_weread_targets())

    def get_channels(self) -> list[dict[str, Any]]:
        # 1. 优先使用用户显式配置的外部有效 RSS Feed（忽略默认占位地址）
        custom_rss_feeds = [
            {"mode": "rss", **feed}
            for feed in self.feeds
            if str(feed.get("url", "")).strip()
            and "127.0.0.1:8001/feed/szu_ce_alumni.rss" not in str(feed.get("url", "")).strip()
        ]
        if custom_rss_feeds:
            return custom_rss_feeds

        # 2. 次优使用官方微信读书直连（零第三方中转，已扫码保存 wr_vid + wr_skey）
        if self.weread_direct_enabled:
            return [
                {"mode": "weread_direct", "name": acc_name, "book_id": book_id}
                for acc_name, book_id in self._resolve_weread_targets()
            ]

        # 3. 降级使用微信公众平台原生直抓
        if self.mp_native_enabled:
            return [{"mode": "mp_native", "name": acc} for acc in self.mp_accounts]
        return [{"mode": "rss", **feed} for feed in self.feeds]

    def fetch_incremental(
        self,
        existing_url_hashes: set[str] | None = None,
        max_pages: int | None = None,
    ) -> CollectorResult:
        self._weread_direct_used = False
        self._weread_direct_empty = False
        if not self.get_channels():
            return CollectorResult(
                source_id=self.source_id,
                source_name=self.source_name,
                status="empty",
                error_message="未配置微信公众号采集源（可点击看板顶部「🔑 扫码登录」直连官方微信读书，或配置 WECHAT_RSS_URLS）",
            )

        result = super().fetch_incremental(
            existing_url_hashes=existing_url_hashes,
            max_pages=1,
        )
        if (
            result.status == "ok"
            and not result.notices
            and result.skipped_existing == 0
        ):
            result.status = "empty"
            if self._weread_direct_used or self._weread_direct_empty:
                result.error_message = WEREAD_EMPTY_GUIDANCE
            else:
                result.error_message = (
                    "公众号信源返回空内容，请点击看板顶部「🔑 扫码登录」直连官方微信读书或检查 RSS 源配置"
                )
        return result

    def fetch_list_page(
        self,
        page: int,
        channel_cfg: dict[str, Any],
        next_url: str | None = None,
    ) -> ListPageResult:
        mode = channel_cfg.get("mode")
        if mode == "weread_direct":
            self._weread_direct_used = True
            items = self._fetch_weread_direct_account(
                account_name=str(channel_cfg.get("name", "")).strip() or "微信公众号",
                book_id=str(channel_cfg.get("book_id", "")).strip(),
            )
            return ListPageResult(items=items, has_next=False)

        if mode == "mp_native":
            items = self._fetch_mp_native_account(str(channel_cfg.get("name", "")))
            return ListPageResult(items=items, has_next=False)

        feed_url = str(channel_cfg.get("url", "")).strip()
        feed_name = str(channel_cfg.get("name", "微信公众号")).strip() or "微信公众号"
        if not feed_url:
            return ListPageResult(items=[], has_next=False)

        req_headers = dict(self.headers)
        if self.token:
            req_headers["Authorization"] = f"Bearer {self.token}"

        response = self.client.get(feed_url, headers=req_headers)
        if response.status_code in (401, 403):
            raise SourceAuthExpiredError(
                f"公众号 RSS 源 {feed_name} 鉴权失败 (HTTP {response.status_code})，请重新扫码登录或更新 Token"
            )
        response.raise_for_status()

        raw_text = response.text
        self._check_auth_error_markers(raw_text, feed_name)

        content_type = response.headers.get("content-type", "").lower()
        stripped = raw_text.lstrip()
        if "json" in content_type or stripped.startswith(("{", "[")):
            items = self._parse_json_feed(response.json(), feed_name)
        else:
            items = self._parse_xml_feed(raw_text, feed_name)

        return ListPageResult(items=items, has_next=False)

    # ======================== 模式一点五：官方微信读书直连（免第三方中转） ========================
    def _weread_headers(self, cookie_header: str, meta: dict[str, str], for_api: bool = False) -> dict[str, str]:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Referer": "https://weread.qq.com/",
            "Origin": "https://weread.qq.com",
            "Cookie": cookie_header,
            "Accept": "application/json, text/plain, */*",
        }
        if for_api:
            if meta.get("wr_vid"):
                headers["vid"] = meta["wr_vid"]
            if meta.get("wr_skey"):
                headers["skey"] = meta["wr_skey"]
        return headers

    def _check_weread_auth_error(self, payload: Any, account_name: str) -> None:
        if not isinstance(payload, dict):
            return
        raw_code = payload.get("errcode")
        if raw_code is None:
            raw_code = payload.get("errCode")
        err_code: int | None = None
        if raw_code is not None:
            try:
                err_code = int(raw_code)
            except (TypeError, ValueError):
                err_code = None

        err_msg = str(
            payload.get("errmsg")
            or payload.get("errMsg")
            or payload.get("errlog")
            or ""
        ).lower()
        if (err_code in WEREAD_AUTH_EXPIRED_ERRCODES) or any(
            k in err_msg
            for k in ("登录超时", "请重新登录", "invalid skey", "not login", "login expired", "need login")
        ):
            raise SourceAuthExpiredError(
                f"官方微信读书登录态已过期（公众号：{account_name}，errcode={err_code}），"
                "请点击看板顶部「🔑 扫码登录」重新扫码"
            )

    def _fetch_weread_direct_account(
        self, account_name: str, book_id: str
    ) -> list[FetchedNotice]:
        cookie_header, meta = self._get_weread_auth()
        if not (cookie_header and meta.get("wr_vid") and meta.get("wr_skey")):
            raise SourceAuthExpiredError(
                "尚未扫码登录官方微信读书，请点击看板顶部「🔑 扫码登录」完成微信扫码"
            )
        if not book_id:
            return []

        endpoints = (
            (
                "weread_web_mp",
                WEREAD_WEB_MP_ARTICLES_URL,
                {"bookId": book_id, "offset": 0},
                False,
            ),
            (
                "weread_api_book",
                WEREAD_API_BOOK_ARTICLES_URL,
                {"bookId": book_id, "offset": 0, "count": 10},
                True,
            ),
        )

        for ep_name, url, params, is_api in endpoints:
            headers = self._weread_headers(cookie_header, meta, for_api=is_api)
            try:
                resp = self.client.get(url, params=params, headers=headers)
            except httpx.HTTPError as exc:
                logger.warning("[%s] %s 请求异常 (%s): %s", self.source_id, ep_name, book_id, exc)
                continue

            if resp.status_code in (401, 403):
                raise SourceAuthExpiredError(
                    f"官方微信读书登录态已过期 (HTTP {resp.status_code})，请点击看板顶部「🔑 扫码登录」重新扫码"
                )
            if resp.status_code >= 400:
                logger.warning(
                    "[%s] %s 返回 HTTP %s (%s)，尝试备用接口",
                    self.source_id,
                    ep_name,
                    resp.status_code,
                    book_id,
                )
                continue

            try:
                payload = resp.json()
            except ValueError:
                self._check_auth_error_markers(resp.text, account_name)
                continue

            self._check_weread_auth_error(payload, account_name)
            parsed = self._parse_weread_articles_payload(payload, account_name, book_id)
            if parsed:
                return parsed

        self._weread_direct_empty = True
        return []

    def _parse_weread_articles_payload(
        self, payload: Any, account_name: str, book_id: str
    ) -> list[FetchedNotice]:
        raw_items: list[dict[str, Any]] = []
        if isinstance(payload, dict):
            candidates = (
                payload.get("articles")
                or payload.get("mpArticles")
                or payload.get("data")
                or payload.get("list")
                or payload.get("items")
                or []
            )
            if isinstance(candidates, dict):
                candidates = (
                    candidates.get("articles")
                    or candidates.get("mpArticles")
                    or candidates.get("list")
                    or candidates.get("items")
                    or []
                )
            if isinstance(candidates, list):
                raw_items = [item for item in candidates if isinstance(item, dict)]
        elif isinstance(payload, list):
            raw_items = [item for item in payload if isinstance(item, dict)]

        notices: list[FetchedNotice] = []
        for art in raw_items:
            title = str(art.get("title") or art.get("articleTitle") or "").strip()
            link = str(
                art.get("url")
                or art.get("mp_url")
                or art.get("mpUrl")
                or art.get("link")
                or art.get("articleUrl")
                or ""
            ).strip()
            if not title or not link:
                continue

            summary = str(
                art.get("abstract")
                or art.get("digest")
                or art.get("summary")
                or art.get("intro")
                or ""
            ).strip()
            author = str(art.get("author") or art.get("mpName") or account_name).strip() or account_name

            raw_ts = (
                art.get("publish_time")
                if art.get("publish_time") is not None
                else art.get("publishTime")
                if art.get("publishTime") is not None
                else art.get("createTime")
                if art.get("createTime") is not None
                else art.get("updateTime")
            )
            published_at = ""
            if isinstance(raw_ts, (int, float)) and raw_ts > 0:
                ts_sec = raw_ts / 1000.0 if raw_ts > 1e12 else float(raw_ts)
                published_at = datetime.fromtimestamp(ts_sec, tz=timezone.utc).strftime("%Y-%m-%d")
            elif isinstance(raw_ts, str) and raw_ts.strip():
                if raw_ts.strip().isdigit():
                    num = float(raw_ts.strip())
                    ts_sec = num / 1000.0 if num > 1e12 else num
                    published_at = datetime.fromtimestamp(ts_sec, tz=timezone.utc).strftime("%Y-%m-%d")
                else:
                    published_at = extract_date_str(raw_ts) or raw_ts.strip()[:10]

            notices.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=account_name,
                    department=author,
                    title=title,
                    url=link,
                    published_at=published_at,
                    summary_snippet=summary,
                    extra_meta={
                        "feed_name": account_name,
                        "book_id": book_id,
                        "format": "weread_direct",
                    },
                )
            )
        return notices

    # ======================== 模式二：微信公众平台后台原生直抓 ========================
    def _mp_headers(self) -> dict[str, str]:
        return {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Referer": "https://mp.weixin.qq.com/",
            "Cookie": self.mp_cookie,
            "Accept": "application/json, text/plain, */*",
        }

    def _check_mp_base_resp(self, payload: dict[str, Any], account_name: str) -> None:
        base_resp = payload.get("base_resp")
        if not isinstance(base_resp, dict):
            return
        ret = int(base_resp.get("ret", 0) or 0)
        err_msg = str(base_resp.get("err_msg") or "").lower()
        if ret in MP_AUTH_EXPIRED_RETS or any(
            k in err_msg for k in ("invalid session", "expired", "need login", "no login")
        ):
            raise SourceAuthExpiredError(
                f"微信公众平台原生抓取登录态失效（公众号：{account_name}，ret={ret}），请重新登录 mp.weixin.qq.com 更新 WECHAT_MP_TOKEN 与 WECHAT_MP_COOKIE"
            )
        if ret == MP_RATE_LIMIT_RET or "freq control" in err_msg:
            raise SourceRateLimitedError(
                f"微信公众平台触发跨号频控（ret={ret} freq control，非登录失效；新注册个人订阅号调用跨号列表接口易受限），"
                "已自动进入冷却保护；推荐点击看板顶部「🔑 扫码登录」直连官方微信读书（免第三方中转），或查看土木教育基金会官网通知"
            )

    def _is_in_rate_limit_cooldown(self) -> tuple[bool, int]:
        if not self._owns_client or not MP_RATE_LIMIT_COOLDOWN_PATH.exists():
            return False, 0
        try:
            data = json.loads(MP_RATE_LIMIT_COOLDOWN_PATH.read_text(encoding="utf-8"))
            until_ts = float(data.get("cooldown_until", 0) or 0)
            remaining = int(until_ts - time.time())
            if remaining > 0:
                return True, remaining
        except Exception:
            pass
        return False, 0

    def _mark_rate_limit_cooldown(self) -> None:
        if not self._owns_client:
            return
        try:
            MP_RATE_LIMIT_COOLDOWN_PATH.parent.mkdir(parents=True, exist_ok=True)
            MP_RATE_LIMIT_COOLDOWN_PATH.write_text(
                json.dumps(
                    {
                        "cooldown_until": time.time() + MP_RATE_LIMIT_COOLDOWN_SECONDS,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _clear_rate_limit_cooldown(self) -> None:
        if self._owns_client and MP_RATE_LIMIT_COOLDOWN_PATH.exists():
            try:
                MP_RATE_LIMIT_COOLDOWN_PATH.unlink()
            except Exception:
                pass

    def _load_cached_fakeid(self, account_name: str) -> tuple[str, str] | None:
        if not self._owns_client or not MP_FAKEID_CACHE_PATH.exists():
            return None
        try:
            cache = json.loads(MP_FAKEID_CACHE_PATH.read_text(encoding="utf-8"))
            entry = cache.get(account_name)
            if isinstance(entry, dict) and entry.get("fakeid"):
                return str(entry["fakeid"]), str(entry.get("nickname") or account_name)
        except Exception:
            pass
        return None

    def _save_cached_fakeid(self, account_name: str, fakeid: str, nickname: str) -> None:
        if not self._owns_client:
            return
        try:
            MP_FAKEID_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            cache: dict[str, Any] = {}
            if MP_FAKEID_CACHE_PATH.exists():
                cache = json.loads(MP_FAKEID_CACHE_PATH.read_text(encoding="utf-8"))
            cache[account_name] = {"fakeid": fakeid, "nickname": nickname}
            MP_FAKEID_CACHE_PATH.write_text(
                json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

    def _fetch_mp_native_account(self, account_name: str) -> list[FetchedNotice]:
        in_cooldown, remain_sec = self._is_in_rate_limit_cooldown()
        if in_cooldown:
            remain_min = max(1, (remain_sec + 59) // 60)
            raise SourceRateLimitedError(
                f"微信公众平台频控冷却中（剩余约 {remain_min} 分钟，避免高频请求延长封禁）；"
                "推荐点击看板顶部「🔑 扫码登录」直连官方微信读书，或直接查看土木教育基金会官网通知"
            )

        headers = self._mp_headers()

        cached = self._load_cached_fakeid(account_name)
        if cached:
            fakeid, nickname = cached
        else:
            # 1. searchbiz 查找公众号 fakeid（并本地缓存减少频控触发）
            search_resp = self.client.get(
                MP_SEARCHBIZ_URL,
                params={
                    "action": "search_biz",
                    "begin": 0,
                    "count": 5,
                    "query": account_name,
                    "token": self.mp_token,
                    "lang": "zh_CN",
                    "f": "json",
                    "ajax": 1,
                },
                headers=headers,
            )
            if search_resp.status_code in (401, 403):
                raise SourceAuthExpiredError(
                    f"微信公众平台鉴权失败 (HTTP {search_resp.status_code})，请更新 WECHAT_MP_TOKEN 与 WECHAT_MP_COOKIE"
                )
            search_resp.raise_for_status()
            search_data = search_resp.json()
            try:
                self._check_mp_base_resp(search_data, account_name)
            except SourceRateLimitedError:
                self._mark_rate_limit_cooldown()
                raise

            biz_list = search_data.get("list") or []
            if not biz_list:
                logger.warning("[%s] searchbiz 未检索到公众号: %s", self.source_id, account_name)
                return []

            chosen = next(
                (b for b in biz_list if str(b.get("nickname", "")).strip() == account_name),
                biz_list[0],
            )
            fakeid = str(chosen.get("fakeid") or "").strip()
            nickname = str(chosen.get("nickname") or account_name).strip()
            if not fakeid:
                return []
            self._save_cached_fakeid(account_name, fakeid, nickname)
            if self._owns_client:
                time.sleep(2.5)

        # 2. 双接口降级拉取：先试 appmsgpublish (count=5)，若遇频控或空结果再试经典 appmsg?action=list_ex (count=5)
        rate_limit_exc: SourceRateLimitedError | None = None
        for endpoint_name, url, params in (
            (
                "appmsgpublish",
                MP_APPMSGPUBLISH_URL,
                {
                    "sub": "list",
                    "search_field": "null",
                    "begin": 0,
                    "count": 5,
                    "query": "",
                    "fakeid": fakeid,
                    "type": "101_1",
                    "free_publish_type": 1,
                    "sub_action": "list_ex",
                    "token": self.mp_token,
                    "lang": "zh_CN",
                    "f": "json",
                    "ajax": 1,
                },
            ),
            (
                "appmsg_list_ex",
                MP_APPMSG_LIST_EX_URL,
                {
                    "action": "list_ex",
                    "begin": 0,
                    "count": 5,
                    "fakeid": fakeid,
                    "type": 9,
                    "query": "",
                    "token": self.mp_token,
                    "lang": "zh_CN",
                    "f": "json",
                    "ajax": 1,
                },
            ),
        ):
            pub_resp = self.client.get(url, params=params, headers=headers)
            if pub_resp.status_code in (401, 403):
                raise SourceAuthExpiredError(
                    f"微信公众平台鉴权失败 (HTTP {pub_resp.status_code})，请更新 WECHAT_MP_TOKEN 与 WECHAT_MP_COOKIE"
                )
            pub_resp.raise_for_status()
            pub_data = pub_resp.json()
            try:
                self._check_mp_base_resp(pub_data, nickname)
            except SourceRateLimitedError as exc:
                logger.warning("[%s] %s 触发频控，尝试下一接口: %s", self.source_id, endpoint_name, exc)
                rate_limit_exc = exc
                continue

            parsed = self._parse_mp_publish_payload(pub_data, nickname)
            if parsed:
                self._clear_rate_limit_cooldown()
                return parsed

        if rate_limit_exc is not None:
            self._mark_rate_limit_cooldown()
            raise rate_limit_exc
        return []

    def _parse_mp_publish_payload(
        self, payload: dict[str, Any], account_name: str
    ) -> list[FetchedNotice]:
        raw_articles: list[dict[str, Any]] = []

        # 结构 A: publish_page -> publish_list -> publish_info -> appmsgex
        publish_page = payload.get("publish_page")
        if isinstance(publish_page, str) and publish_page.strip():
            try:
                publish_page = json.loads(publish_page)
            except json.JSONDecodeError:
                publish_page = {}
        if isinstance(publish_page, dict):
            for entry in publish_page.get("publish_list") or []:
                if not isinstance(entry, dict):
                    continue
                pub_info = entry.get("publish_info")
                if isinstance(pub_info, str) and pub_info.strip():
                    try:
                        pub_info = json.loads(pub_info)
                    except json.JSONDecodeError:
                        pub_info = {}
                if isinstance(pub_info, dict):
                    for art in pub_info.get("appmsgex") or []:
                        if isinstance(art, dict):
                            raw_articles.append(art)

        # 结构 B（兼容 app_msg_list）
        if not raw_articles and isinstance(payload.get("app_msg_list"), list):
            raw_articles = [a for a in payload["app_msg_list"] if isinstance(a, dict)]

        notices: list[FetchedNotice] = []
        for art in raw_articles:
            title = str(art.get("title") or "").strip()
            link = str(art.get("link") or art.get("url") or "").strip()
            if not title or not link:
                continue

            digest = str(art.get("digest") or art.get("summary") or "").strip()
            ts = art.get("update_time") or art.get("create_time")
            published_at = ""
            if isinstance(ts, (int, float)) and ts > 0:
                published_at = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
            elif isinstance(ts, str):
                published_at = extract_date_str(ts) or ts[:10]

            notices.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=account_name,
                    department=account_name,
                    title=title,
                    url=link,
                    published_at=published_at,
                    summary_snippet=digest,
                    extra_meta={"feed_name": account_name, "format": "mp_native"},
                )
            )
        return notices

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        """当推文尚无正文（如 mp_native 模式）时，拉取 mp.weixin.qq.com 文章正文并清洗。"""
        if notice.content_text or not notice.url:
            return notice
        try:
            resp = self.client.get(
                notice.url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                    )
                },
            )
            resp.raise_for_status()
        except Exception as exc:
            logger.warning("[%s] 拉取公众号正文失败 (%s): %s", self.source_id, notice.url, exc)
            return notice

        soup = BeautifulSoup(resp.text, "lxml")
        content_node = soup.select_one("#js_content, .rich_media_content, article")
        target = content_node or soup.body or soup
        notice.content_html = str(target)
        notice.content_text = clean_html_to_text(target)
        return notice

    # ======================== 模式一：RSS / Atom / JSON Feed ========================
    def _check_auth_error_markers(self, text: str, feed_name: str) -> None:
        sample = text[:2000].lower()
        if "<item>" in sample or "<entry>" in sample:
            return
        for marker in self.auth_markers:
            if marker and marker in sample:
                raise SourceAuthExpiredError(
                    f"公众号 RSS 源 {feed_name} 检测到登录态失效提示 ({marker})"
                )

    def _parse_json_feed(self, payload: Any, feed_name: str) -> list[FetchedNotice]:
        raw_items: list[dict[str, Any]] = []
        feed_title = feed_name

        if isinstance(payload, dict):
            feed_title = str(payload.get("title") or feed_name).strip()
            candidate = (
                payload.get("items")
                or payload.get("data")
                or payload.get("articles")
                or []
            )
            if isinstance(candidate, dict):
                candidate = candidate.get("items") or candidate.get("list") or []
            if isinstance(candidate, list):
                raw_items = [item for item in candidate if isinstance(item, dict)]
        elif isinstance(payload, list):
            raw_items = [item for item in payload if isinstance(item, dict)]

        notices: list[FetchedNotice] = []
        for entry in raw_items:
            title = str(entry.get("title") or "").strip()
            link = str(
                entry.get("url")
                or entry.get("link")
                or entry.get("external_url")
                or ""
            ).strip()
            if not title or not link:
                continue

            html_body = str(
                entry.get("content_html")
                or entry.get("content")
                or entry.get("description")
                or ""
            )
            plain_body = str(entry.get("content_text") or "").strip()
            if not plain_body and html_body:
                plain_body = clean_html_to_text(html_body)
            summary = str(entry.get("summary") or "").strip() or plain_body[:240]

            raw_date = str(
                entry.get("date_published")
                or entry.get("pubDate")
                or entry.get("publish_time")
                or entry.get("updated")
                or ""
            )
            published_at = extract_date_str(raw_date) or raw_date[:10]

            author_val = entry.get("author")
            if isinstance(author_val, dict):
                author = str(author_val.get("name") or feed_title)
            else:
                author = str(author_val or feed_title)

            notices.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=feed_title,
                    department=author,
                    title=title,
                    url=link,
                    published_at=published_at,
                    summary_snippet=summary,
                    content_text=plain_body,
                    content_html=html_body,
                    extra_meta={"feed_name": feed_name, "format": "json_feed"},
                )
            )
        return notices

    def _parse_xml_feed(self, xml_text: str, feed_name: str) -> list[FetchedNotice]:
        parsed = feedparser.parse(xml_text)
        feed_title = str(parsed.feed.get("title") or feed_name).strip()

        notices: list[FetchedNotice] = []
        for entry in parsed.entries:
            title = str(entry.get("title") or "").strip()
            link = str(entry.get("link") or "").strip()
            if not title or not link:
                continue

            html_body = ""
            if entry.get("content"):
                first_content = entry.content[0]
                html_body = str(first_content.get("value") or "")
            if not html_body:
                html_body = str(entry.get("summary") or entry.get("description") or "")

            plain_body = clean_html_to_text(html_body)
            summary = clean_html_to_text(str(entry.get("summary") or ""))[:240] or plain_body[:240]

            published_at = ""
            if entry.get("published_parsed"):
                tm = entry.published_parsed
                published_at = f"{tm.tm_year:04d}-{tm.tm_mon:02d}-{tm.tm_mday:02d}"
            elif entry.get("updated_parsed"):
                tm = entry.updated_parsed
                published_at = f"{tm.tm_year:04d}-{tm.tm_mon:02d}-{tm.tm_mday:02d}"
            else:
                raw_date = str(entry.get("published") or entry.get("updated") or "")
                published_at = extract_date_str(raw_date) or raw_date[:10]

            author = str(entry.get("author") or feed_title).strip()

            notices.append(
                FetchedNotice(
                    source_id=self.source_id,
                    channel=feed_title,
                    department=author,
                    title=title,
                    url=link,
                    published_at=published_at,
                    summary_snippet=summary,
                    content_text=plain_body,
                    content_html=html_body,
                    extra_meta={"feed_name": feed_name, "format": "rss_atom"},
                )
            )
        return notices
