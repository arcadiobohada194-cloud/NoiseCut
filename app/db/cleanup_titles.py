"""存量数据库误拼接超长标题幂等清洗工具。

针对历史抓取时列表页 `<a>` 将「日期 + 标题 + 正文摘要」粘连到 `title` 字段的记录，
无损剥离正文摘要到 `summary_snippet`（保留原有 `content_text`），并同步修复
`raw_notices.title`、`curated_notices.title` 与 `event_groups.canonical_title`。
"""

from __future__ import annotations

from sqlalchemy import select

from app.collectors.base import split_glued_title
from app.db.models import CuratedNotice, EventGroup, RawNotice, utcnow
from app.db.session import DatabaseManager


def clean_glued_titles_in_db(db: DatabaseManager) -> dict[str, int]:
    """幂等清洗数据库中所有粘连超长标题，不丢失任何正文/摘要数据。"""
    stats = {
        "raw_updated": 0,
        "curated_updated": 0,
        "groups_updated": 0,
    }
    now = utcnow()

    with db.session() as session:
        raw_map: dict[int, RawNotice] = {}
        for raw in session.scalars(select(RawNotice)).all():
            clean_title, extra = split_glued_title(raw.title)
            if clean_title and clean_title != raw.title:
                raw.title = clean_title
                if extra and not (raw.summary_snippet or "").strip():
                    raw.summary_snippet = extra
                stats["raw_updated"] += 1
            raw_map[raw.id] = raw

        group_lead_title: dict[int, str] = {}
        for curated in session.scalars(select(CuratedNotice)).all():
            raw = raw_map.get(curated.raw_notice_id)
            clean_curated, _ = split_glued_title(curated.title)
            # 若原始 raw 标题已更短且更干净（例如之前被截断在 120 字），优先采用 raw 的干净标题
            target_title = clean_curated
            if raw is not None and raw.title:
                if len(clean_curated) > len(raw.title) + 8 or "…" in clean_curated:
                    target_title = raw.title
            if target_title and target_title != curated.title:
                curated.title = target_title[:120]
                curated.updated_at = now
                stats["curated_updated"] += 1

            if curated.event_group_id is not None and curated.event_group_id not in group_lead_title:
                group_lead_title[curated.event_group_id] = curated.title

        for grp in session.scalars(select(EventGroup)).all():
            clean_grp, _ = split_glued_title(grp.canonical_title)
            lead_title = group_lead_title.get(grp.id)
            target_grp_title = clean_grp
            if lead_title and (len(clean_grp) > len(lead_title) + 8 or "…" in clean_grp):
                target_grp_title = lead_title
            if target_grp_title and target_grp_title != grp.canonical_title:
                grp.canonical_title = target_grp_title[:120]
                grp.updated_at = now
                stats["groups_updated"] += 1

    return stats


if __name__ == "__main__":
    from app.config_loader import load_config

    cfg = load_config()
    manager = DatabaseManager(cfg.database_url)
    manager.init_db()
    result = clean_glued_titles_in_db(manager)
    print(f"Title cleanup completed: {result}")
