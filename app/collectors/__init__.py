"""四大目标信源增量采集器包。"""

from app.collectors.base import (
    Attachment,
    BaseCollector,
    CollectorResult,
    FetchedNotice,
    ListPageResult,
    SourceAuthExpiredError,
)
from app.collectors.cpipc import CpipcCollector
from app.collectors.szu_board import SzuBoardCollector
from app.collectors.szu_ce import SzuCeCollector
from app.collectors.wechat_rss import WechatRssCollector

COLLECTOR_REGISTRY: dict[str, type[BaseCollector]] = {
    "szu_board": SzuBoardCollector,
    "szu_ce": SzuCeCollector,
    "cpipc": CpipcCollector,
    "wechat_rss": WechatRssCollector,
}

__all__ = [
    "Attachment",
    "BaseCollector",
    "CollectorResult",
    "FetchedNotice",
    "ListPageResult",
    "SourceAuthExpiredError",
    "SzuBoardCollector",
    "SzuCeCollector",
    "CpipcCollector",
    "WechatRssCollector",
    "COLLECTOR_REGISTRY",
]
