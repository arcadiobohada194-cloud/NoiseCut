"""演示数据注入与清空工具（幂等安全，含起止日期、三大重点方向与默认 3 项星标个人日历）。

用法示例：
    python scripts/seed_demo.py --seed
    python scripts/seed_demo.py --clear
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config_loader import AppConfig, load_config
from app.db.models import CuratedNotice, EventGroup, RawNotice, SourceState, utcnow
from app.db.session import DatabaseManager, compute_url_hash, parse_datetime_soft
from app.notifier.ics_feed import export_ics_file
from app.pipeline.cluster import EventClusterer


def _configure_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _dt_plus(days: int, hour: int = 17, minute: int = 0) -> str:
    target = (datetime.now() + timedelta(days=days)).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    return target.strftime("%Y-%m-%d %H:%M")


def _date_ago(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")


def seed_demo_data(
    db: DatabaseManager,
    config: AppConfig,
    *,
    ics_path: Path | None = None,
) -> dict[str, int]:
    """幂等注入贴合深大土木（奖学金申请、招聘会、学科竞赛）语境的演示数据。"""
    db.init_db()

    # 1. 更新四大信源状态
    source_statuses = [
        ("szu_board", "深圳大学校园公文通", "ok", "https://www1.szu.edu.cn/board/view.asp?id=demo104", _date_ago(0), None, 8),
        ("szu_ce", "深大土木与交通工程学院官网", "ok", "https://ce.szu.edu.cn/info/1025/demo203.htm", _date_ago(0), None, 6),
        ("cpipc", "中国研究生创新实践系列大赛（研创网）", "ok", "https://cpipc.acge.org.cn/cw/detail/demo301", _date_ago(1), None, 2),
        ("wechat_rss", "微信公众号订阅（深大土木校友会等）", "ok", "https://mp.weixin.qq.com/s/demo_zz2026", _date_ago(1), None, 3),
    ]
    for sid, sname, status, wm_url, wm_dt, err, total in source_statuses:
        with db.session() as session:
            st = session.get(SourceState, sid)
            if st is None:
                st = SourceState(source_id=sid, source_name=sname)
                session.add(st)
            st.source_name = sname
            st.last_status = status
            st.last_sync_at = utcnow()
            st.last_success_at = utcnow()
            st.watermark_url = wm_url
            st.watermark_published_at = wm_dt
            st.last_error = err
            st.total_fetched = max(st.total_fetched or 0, total)

    # 动态相对日期：保证任何日期打开看板与月历均清晰呈现起止跨度与倒计时
    st_zz, dl_zz = _dt_plus(-1, 9, 0), _dt_plus(3, 17, 0)
    st_fair, dl_fair = _dt_plus(4, 14, 0), _dt_plus(4, 17, 30)
    st_cscec, dl_cscec = _dt_plus(5, 19, 0), _dt_plus(5, 21, 0)
    st_gold, dl_gold = _dt_plus(0, 9, 0), _dt_plus(7, 17, 0)
    st_sc, dl_sc_college, dl_sc_school, dl_sc_national = (
        _dt_plus(1, 9, 0),
        _dt_plus(10, 17, 0),
        _dt_plus(18, 17, 0),
        _dt_plus(28, 23, 59),
    )
    st_tuimian, dl_tuimian = _dt_plus(2, 9, 0), _dt_plus(12, 17, 0)
    st_thesis, dl_thesis = _dt_plus(3, 9, 0), _dt_plus(14, 17, 0)
    st_exchange, dl_exchange = _dt_plus(2, 9, 0), _dt_plus(21, 23, 59)
    st_job, dl_job = _dt_plus(0, 9, 0), _dt_plus(9, 18, 0)

    # 2. 有效重要通知样本（覆盖三大核心方向 + 7个年级差异化 + 默认 3 项星标入个人日历）
    curated_demos = [
        # ★ 默认星标 1：奖学金申请（带开始→截止跨度）
        {
            "source_id": "wechat_rss",
            "channel": "深大土木与交通工程学院校友会",
            "department": "深大土木与交通工程学院校友会",
            "title": "基金会 | 2026年正中关爱助学金与专项奖学金评选通知",
            "url": "https://mp.weixin.qq.com/s/demo_zz2026",
            "published_at": _date_ago(1),
            "content_text": f"面向深大土木与交通工程学院全日制本科生及研究生，资助标准5000元/人。申报时间：{st_zz}至{dl_zz}，请将申请表交至致工楼A座学院学工办。",
            "attachments": [{"name": "附件1：2026年正中关爱助学金申请表.docx", "url": "https://ce.szu.edu.cn/files/demo_zz_form.docx"}],
            "l2_score": 118.0,
            "l2_hits": ["+18 正中关爱", "+22 助学金", "+22 专项奖学金", "+14 评选", "+10 正则:明确截止日期"],
            "priority": "P0",
            "category": "奖助评优",
            "summary": f"面向土木与交通工程学院全日制本科生与研究生，资助标准 5000 元/人，申报期 {st_zz} 至 {dl_zz}。",
            "target_audience": "土木与交通工程学院全日制本科生、研究生",
            "start_at": st_zz,
            "deadlines": [{"label": "学院纸质申请表提交截止", "datetime": dl_zz}],
            "evidence_quote": f"申报时间：{st_zz}至{dl_zz}，资助标准5000元/人，请将申请表交至致工楼A座学院学工办。",
            "is_starred": True,
            "user_note": "提前打印成绩单并找辅导员签字",
        },
        # ★ 默认星标 2：大型双选招聘会（同日精确起止 14:00-17:30）
        {
            "source_id": "szu_board",
            "channel": "就业信息",
            "department": "招生就业指导中心",
            "title": "关于举办深圳大学土木建工与智能建造秋季大型双选招聘会的通知",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo104",
            "published_at": _date_ago(1),
            "content_text": f"定于{st_fair}至{dl_fair}在粤海校区元平体育馆举办大型双选会，深铁集团、中建、中铁、中交、华润置地及各大市政设计院共65家重点单位进校直招应届全职与暑期实习生。",
            "attachments": [{"name": "参会65家名企岗位汇总表.xlsx", "url": "https://www1.szu.edu.cn/board/upload/demo_fair_list.xlsx"}],
            "l2_score": 124.0,
            "l2_hits": ["+12 重点单位:招生就业指导中心", "+24 大型双选会", "+22 招聘会", "+14 深铁", "+14 中建", "+14 中铁"],
            "priority": "P0",
            "category": "招聘就业",
            "summary": f"65 家土木建工头部央国企与设计院进校双选（含应届全职与暑期实习），举办时间 {st_fair} ~ {dl_fair}（粤海校区元平体育馆）。",
            "target_audience": "本科生、研究生（大四/研三求职及大三/研二实习重点推荐）",
            "start_at": st_fair,
            "deadlines": [{"label": "双选会举办结束", "datetime": dl_fair}],
            "evidence_quote": f"定于{st_fair}至{dl_fair}在粤海校区元平体育馆举办大型双选会，深铁集团、中建、中铁等65家重点单位现场直招。",
            "is_starred": True,
            "user_note": "准备 10 份纸质简历，重点投递深铁与中建三局",
        },
        # 中建专场宣讲会
        {
            "source_id": "szu_ce",
            "channel": "就业招聘",
            "department": "土木与交通工程学院",
            "title": "中建三局华南公司2026校园招聘深大土木专场宣讲会及现场面试通知",
            "url": "https://ce.szu.edu.cn/info/1025/demo203.htm",
            "published_at": _date_ago(1),
            "content_text": f"宣讲时间：{st_cscec}至{dl_cscec}，地点致工楼B座报告厅。面向土木工程、交通工程、工程管理、智能建造本硕毕业生，现场投递简历直通初面。",
            "attachments": [],
            "l2_score": 96.0,
            "l2_hits": ["+12 重点单位:土木与交通工程学院", "+20 专场宣讲会", "+20 校园招聘", "+14 中建"],
            "priority": "P1",
            "category": "招聘就业",
            "summary": f"中建三局华南公司院内专场宣讲与直通面试，时间 {st_cscec} ~ {dl_cscec}（致工楼 B 座报告厅）。",
            "target_audience": "土木与交通工程学院应届本科生、硕士研究生",
            "start_at": st_cscec,
            "deadlines": [{"label": "宣讲会及现场投递结束", "datetime": dl_cscec}],
            "evidence_quote": f"宣讲时间：{st_cscec}至{dl_cscec}，地点致工楼B座报告厅，现场投递简历直通初面。",
            "is_starred": False,
        },
        # 金种子创新创业选拔
        {
            "source_id": "szu_ce",
            "channel": "参赛信息",
            "department": "土木与交通工程学院",
            "title": "关于开展2026年土木与交通工程学院“金种子”创新创业项目选拔申报的通知",
            "url": "https://ce.szu.edu.cn/info/1025/demo201.htm",
            "published_at": _date_ago(2),
            "content_text": f"欢迎本院本科生、研究生组队申报，立项团队最高可获2万元科创资助，申报开放期：{st_gold}至{dl_gold}。",
            "attachments": [
                {"name": "附件1：金种子项目申报书模板.docx", "url": "https://ce.szu.edu.cn/files/demo_gold_seed.docx"},
                {"name": "附件2：土木学院历年立项指南.pdf", "url": "https://ce.szu.edu.cn/files/demo_gold_guide.pdf"},
            ],
            "l2_score": 88.0,
            "l2_hits": ["+12 重点单位:土木与交通工程学院", "+22 金种子", "+14 创新创业", "+14 选拔", "+14 申报"],
            "priority": "P0",
            "category": "学科竞赛",
            "summary": f"土木学院重点科创孵化项目，立项最高资助 2 万元，开放申报 {st_gold} 至 {dl_gold}。",
            "target_audience": "土木与交通工程学院本科生、研究生",
            "start_at": st_gold,
            "deadlines": [{"label": "学院申报书提交截止", "datetime": dl_gold}],
            "evidence_quote": f"立项团队最高可获2万元科创资助，申报开放期：{st_gold}至{dl_gold}。",
            "is_starred": False,
        },
        # ★ 默认星标 3：三源跨平台聚合样本（研创网 + 校公文通 + 土木学院）
        {
            "source_id": "cpipc",
            "channel": "研创网资讯|智慧城市",
            "department": "中国研究生创新实践系列大赛组委会",
            "title": "第十二届中国研究生智慧城市技术与创意设计大赛参赛报名通知",
            "url": "https://cpipc.acge.org.cn/cw/detail/demo301",
            "published_at": _date_ago(5),
            "content_text": f"本届智慧城市大赛设智能建造、智慧交通赛道，报名期：{st_sc}至{dl_sc_national}。",
            "attachments": [{"name": "第十二届智慧城市大赛竞赛指南.pdf", "url": "https://cpipc.acge.org.cn/files/demo_smartcity.pdf"}],
            "l2_score": 80.0,
            "l2_hits": ["+6 信源:cpipc", "+18 智慧城市", "+14 大赛", "+10 报名", "+10 正则:明确截止日期"],
            "priority": "P1",
            "category": "学科竞赛",
            "summary": f"国家级研究生重点学科竞赛，含智能建造与智慧交通赛道，官网总截止 {dl_sc_national}。",
            "target_audience": "全体硕士、博士研究生（含已获推免资格大四本科生）",
            "start_at": st_sc,
            "deadlines": [{"label": "国赛网报与作品提交截止", "datetime": dl_sc_national}],
            "evidence_quote": f"本届智慧城市大赛报名期：{st_sc}至{dl_sc_national}。",
            "is_starred": True,
            "user_note": "先走学院初审盖章，再上研创网提交",
        },
        {
            "source_id": "szu_board",
            "channel": "研究生培养",
            "department": "研究生院",
            "title": "研究生院关于转发2026年中国研究生智慧城市技术与创意设计大赛校内报名的通知",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo101",
            "published_at": _date_ago(3),
            "content_text": f"学校将为入围复赛团队报销参赛注册费与差旅费，请各队伍于{dl_sc_school}前在学校创新实践系统完成备案。",
            "attachments": [{"name": "深大研究生院竞赛资助管理办法.pdf", "url": "https://www1.szu.edu.cn/board/upload/demo_funding.pdf"}],
            "l2_score": 74.0,
            "l2_hits": ["+10 重点单位:研究生院", "+18 智慧城市", "+14 大赛", "+10 报名"],
            "priority": "P1",
            "category": "学科竞赛",
            "summary": f"学校配套资助参赛注册费与差旅费，需于 {dl_sc_school} 前完成校级备案审核。",
            "target_audience": "深圳大学在校研究生",
            "start_at": st_sc,
            "deadlines": [{"label": "校级系统备案截止", "datetime": dl_sc_school}],
            "evidence_quote": f"请各队伍于{dl_sc_school}前在学校创新实践系统完成备案。",
            "is_starred": True,
        },
        {
            "source_id": "szu_ce",
            "channel": "参赛信息",
            "department": "土木与交通工程学院",
            "title": "土木与交通工程学院2026年研究生智慧城市大赛院内初审与盖章通知",
            "url": "https://ce.szu.edu.cn/info/1025/demo202.htm",
            "published_at": _date_ago(1),
            "content_text": f"凡拟代表学院申报2026年研究生智慧城市大赛的队伍，请务必于{dl_sc_college}前提交初审材料至致工楼盖章推荐。",
            "attachments": [{"name": "土木学院院内初审汇总表.xlsx", "url": "https://ce.szu.edu.cn/files/demo_ce_review.xlsx"}],
            "l2_score": 92.0,
            "l2_hits": ["+12 重点单位:土木与交通工程学院", "+18 智慧城市", "+14 大赛", "+12 初审"],
            "priority": "P0",
            "category": "学科竞赛",
            "summary": f"土木学院院内初审及推荐盖章最早截止时间为 {dl_sc_college}，须先通过院内初审再提交校赛/国赛。",
            "target_audience": "土木与交通工程学院研究生",
            "start_at": st_sc,
            "deadlines": [{"label": "院内初审及盖章截止", "datetime": dl_sc_college}],
            "evidence_quote": f"请务必于{dl_sc_college}前提交初审材料至致工楼盖章推荐。",
            "is_starred": True,
        },
        # 大三保研推免通知（本科生专属）
        {
            "source_id": "szu_board",
            "channel": "教务教学",
            "department": "教务部",
            "title": "关于做好本科生推荐免试攻读研究生（推免）资格认定与申请工作的通知",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo105",
            "published_at": _date_ago(2),
            "content_text": f"面向全体符合条件的本科生开放推免资格申请，系统开放期：{st_tuimian}至{dl_tuimian}，逾期不予补报。",
            "attachments": [{"name": "深大推免综合绩点与竞赛加分细则.pdf", "url": "https://www1.szu.edu.cn/board/upload/demo_tuimian.pdf"}],
            "l2_score": 90.0,
            "l2_hits": ["+10 重点单位:教务部", "+24 推荐免试", "+24 推免", "+14 资格认定"],
            "priority": "P1",
            "category": "教务科研",
            "summary": f"本科生保研推免资格认定系统将于 {st_tuimian} 开放，{dl_tuimian} 截止，大三本科生重点必看。",
            "target_audience": "全日制本科生（大三重点关注）",
            "start_at": st_tuimian,
            "deadlines": [{"label": "推免系统申请截止", "datetime": dl_tuimian}],
            "evidence_quote": f"系统开放期：{st_tuimian}至{dl_tuimian}，逾期不予补报。",
            "is_starred": False,
        },
        # 硕士盲审与答辩通知（研究生专属）
        {
            "source_id": "szu_board",
            "channel": "研究生培养",
            "department": "研究生院",
            "title": "关于2026年硕士学位论文盲审送审及毕业答辩工作安排的通知",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo102",
            "published_at": _date_ago(2),
            "content_text": f"拟毕业硕士研究生请于{st_thesis}至{dl_thesis}在研究生管理系统上传盲审论文定稿并完成导师审核。",
            "attachments": [{"name": "硕士学位论文盲审格式自查表.pdf", "url": "https://www1.szu.edu.cn/board/upload/demo_thesis.pdf"}],
            "l2_score": 68.0,
            "l2_hits": ["+10 重点单位:研究生院", "+16 学位论文", "+14 盲审", "+14 答辩"],
            "priority": "P0",
            "category": "教务科研",
            "summary": f"拟毕业硕士须于 {st_thesis} ~ {dl_thesis} 上传盲审论文定稿并完成导师审核，逾期影响毕业答辩。",
            "target_audience": "拟毕业硕士研究生（研三死线）",
            "start_at": st_thesis,
            "deadlines": [{"label": "盲审论文系统定稿截止", "datetime": dl_thesis}],
            "evidence_quote": f"请于{st_thesis}至{dl_thesis}在研究生管理系统上传盲审论文定稿并完成导师审核。",
            "is_starred": False,
        },
        # 海外访学
        {
            "source_id": "szu_board",
            "channel": "国际交流",
            "department": "国际交流与合作部",
            "title": "关于2026年秋季学期海外高校交换生及短期访学项目申报与资助的通知",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo103",
            "published_at": _date_ago(4),
            "content_text": f"面向全校本科生和研究生开放新加坡国立大学、代尔夫特理工等土木名校交换名额，网申时间{st_exchange}至{dl_exchange}，入选可申请最高2万元专项资助。",
            "attachments": [],
            "l2_score": 114.0,
            "l2_hits": ["+8 重点单位:国际交流与合作部", "+18 交换生", "+18 访学", "+14 资助", "+8 正则:明确奖助金额"],
            "priority": "P1",
            "category": "国际交流",
            "summary": f"含新加坡国立、代尔夫特理工等名校土木方向交换名额，最高资助 2 万元，网申 {st_exchange} ~ {dl_exchange}。",
            "target_audience": "全校全日制本科生、研究生",
            "start_at": st_exchange,
            "deadlines": [{"label": "校级网申截止", "datetime": dl_exchange}],
            "evidence_quote": f"网申时间{st_exchange}至{dl_exchange}，入选可申请最高2万元专项资助。",
            "is_starred": False,
        },
        # 校友企业专场招聘与实习
        {
            "source_id": "wechat_rss",
            "channel": "深大土木与交通工程学院校友会",
            "department": "深大土木与交通工程学院校友会",
            "title": "校友会 | 2026年土木建工校友企业专场招聘及暑期实习生招募通知",
            "url": "https://mp.weixin.qq.com/s/demo_job2026",
            "published_at": _date_ago(2),
            "content_text": f"18家大湾区头部建工与交通设计院校友企业直招暑期实习与校招岗位，简历投递期：{st_job}至{dl_job}。",
            "attachments": [],
            "l2_score": 84.0,
            "l2_hits": ["+20 专场招聘", "+18 实习生招募", "+16 暑期实习", "+12 校友企业"],
            "priority": "P1",
            "category": "招聘就业",
            "summary": f"18 家大湾区校友企业定向面向深大土木本科与研究生开放暑期实习与校招岗位，投递期 {st_job} ~ {dl_job}。",
            "target_audience": "土木与交通工程学院本科生、研究生",
            "start_at": st_job,
            "deadlines": [{"label": "简历投递截止", "datetime": dl_job}],
            "evidence_quote": f"18家大湾区头部建工与交通设计院校友企业直招暑期实习与校招岗位，简历投递期：{st_job}至{dl_job}。",
            "is_starred": False,
        },
    ]

    # 3. 回收站拦截样本（覆盖 L1 / L2 / L3 三级拦截）
    recycle_demos = [
        {
            "source_id": "szu_board",
            "channel": "后勤服务",
            "department": "后勤保障部",
            "title": "关于粤海校区南区教学楼及宿舍片区周末停水检修的通知",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo_neg1",
            "published_at": _date_ago(1),
            "status": "filtered_l1",
            "l1_passed": False,
            "l1_reason": "L1黑名单单位拦截: 后勤保障部",
            "l2_score": None,
            "l2_threshold": None,
            "l2_hits": ["BLOCK 单位:后勤保障部"],
            "filter_reason": "L1黑名单单位拦截: 后勤保障部",
        },
        {
            "source_id": "szu_board",
            "channel": "校园安全",
            "department": "安全保卫部",
            "title": "关于丽湖校区部分路段施工临时封路及交通管制的通告",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo_neg2",
            "published_at": _date_ago(2),
            "status": "filtered_l1",
            "l1_passed": False,
            "l1_reason": "L1黑名单单位拦截: 安全保卫部",
            "l2_score": None,
            "l2_threshold": None,
            "l2_hits": ["BLOCK 单位:安全保卫部"],
            "filter_reason": "L1黑名单单位拦截: 安全保卫部",
        },
        {
            "source_id": "wechat_rss",
            "channel": "深大土木与交通工程学院校友会",
            "department": "深大土木与交通工程学院校友会",
            "title": "11月16日！深大土木校友会2025年梧桐山秋季徒步联谊活动报名啦",
            "url": "https://mp.weixin.qq.com/s/demo_neg_hiking",
            "published_at": _date_ago(3),
            "status": "filtered_l2",
            "l1_passed": True,
            "l1_reason": "L1通过",
            "l2_score": -105.0,
            "l2_threshold": 16.0,
            "l2_hits": ["+10 报名", "-45 徒步", "-35 联谊", "-35 聚餐"],
            "filter_reason": "L2得分不足 (-105 < 16)",
        },
        {
            "source_id": "szu_ce",
            "channel": "学院新闻",
            "department": "土木与交通工程学院",
            "title": "【喜报】我院学子在第十七届全国大学生结构设计竞赛中斩获全国一等奖！",
            "url": "https://ce.szu.edu.cn/info/1025/demo_neg_xibao.htm",
            "published_at": _date_ago(2),
            "status": "filtered_l2",
            "l1_passed": True,
            "l1_reason": "L1通过",
            "l2_score": -160.0,
            "l2_threshold": 15.0,
            "l2_hits": ["+12 重点单位:土木与交通工程学院", "+22 结构设计竞赛", "-45 喜报", "-45 热烈祝贺", "-40 斩获", "-38 勇夺"],
            "filter_reason": "L2得分不足 (-160 < 15)",
        },
        {
            "source_id": "szu_ce",
            "channel": "党建园地",
            "department": "土木与交通工程学院",
            "title": "土木与交通工程学院教工第一党支部开展主题党日学习活动回顾",
            "url": "https://ce.szu.edu.cn/info/1025/demo_neg_party.htm",
            "published_at": _date_ago(4),
            "status": "filtered_l2",
            "l1_passed": True,
            "l1_reason": "L1通过",
            "l2_score": -227.0,
            "l2_threshold": 15.0,
            "l2_hits": ["+12 重点单位:土木与交通工程学院", "-45 圆满结束", "-40 活动回顾", "-35 主题党日", "-35 学习心得"],
            "filter_reason": "L2得分不足 (-227 < 15)",
        },
        {
            "source_id": "szu_board",
            "channel": "教务教学",
            "department": "教务部",
            "title": "关于2026年临床医学卓越拔尖班专项奖学金申报的通知",
            "url": "https://www1.szu.edu.cn/board/view.asp?id=demo_neg_med",
            "published_at": _date_ago(1),
            "status": "filtered_l3",
            "l1_passed": True,
            "l1_reason": "L1通过",
            "l2_score": 46.0,
            "l2_threshold": 15.0,
            "l2_hits": ["+10 重点单位:教务部", "+22 专项奖学金", "+14 申报"],
            "filter_reason": "L3语义判定：仅限医学部临床医学专业申报，非土木与交通工程学院受众",
        },
    ]

    inserted_curated = 0
    inserted_recycle = 0
    new_curated_ids: list[int] = []

    with db.session() as session:
        for item in curated_demos:
            u_hash = compute_url_hash(item["url"])
            if session.scalar(select(RawNotice.id).where(RawNotice.url_hash == u_hash)):
                continue
            raw = RawNotice(
                url_hash=u_hash,
                source_id=item["source_id"],
                channel=item["channel"],
                department=item["department"],
                title=item["title"],
                url=item["url"],
                published_at=item["published_at"],
                published_dt=parse_datetime_soft(item["published_at"]),
                content_text=item["content_text"],
                attachments_json=json.dumps(item["attachments"], ensure_ascii=False),
                extra_meta_json=json.dumps({"demo": True}, ensure_ascii=False),
                l1_passed=True,
                l2_score=item["l2_score"],
                l2_threshold=15.0,
                l2_passed=True,
                l2_hits_json=json.dumps(item["l2_hits"], ensure_ascii=False),
                status="processed_l3",
            )
            session.add(raw)
            session.flush()

            start_str = item.get("start_at")
            start_dt = parse_datetime_soft(start_str) if start_str else None
            earliest = (
                parse_datetime_soft(item["deadlines"][0]["datetime"])
                if item["deadlines"]
                else None
            )
            curated = CuratedNotice(
                raw_notice_id=raw.id,
                is_important=True,
                priority=item["priority"],
                category=item["category"],
                title=item["title"],
                summary=item["summary"],
                target_audience=item["target_audience"],
                start_at=start_dt,
                start_at_text=start_str,
                deadlines_json=json.dumps(item["deadlines"], ensure_ascii=False),
                earliest_deadline=earliest,
                user_note=item.get("user_note"),
                evidence_quote=item["evidence_quote"],
                llm_model="demo-seed",
                push_status="pushed",
                pushed_at=utcnow(),
                is_starred=bool(item.get("is_starred", False)),
            )
            session.add(curated)
            session.flush()
            inserted_curated += 1
            new_curated_ids.append(curated.id)

        for item in recycle_demos:
            u_hash = compute_url_hash(item["url"])
            if session.scalar(select(RawNotice.id).where(RawNotice.url_hash == u_hash)):
                continue
            raw = RawNotice(
                url_hash=u_hash,
                source_id=item["source_id"],
                channel=item["channel"],
                department=item["department"],
                title=item["title"],
                url=item["url"],
                published_at=item["published_at"],
                published_dt=parse_datetime_soft(item["published_at"]),
                extra_meta_json=json.dumps({"demo": True}, ensure_ascii=False),
                l1_passed=item["l1_passed"],
                l1_reason=item["l1_reason"],
                l2_score=item["l2_score"],
                l2_threshold=item["l2_threshold"],
                l2_passed=False if item["status"] == "filtered_l2" else (True if item["status"] == "filtered_l3" else False),
                l2_hits_json=json.dumps(item["l2_hits"], ensure_ascii=False),
                status=item["status"],
                filter_reason=item["filter_reason"],
            )
            session.add(raw)
            inserted_recycle += 1

    # 4. 触发跨平台聚合（三源智慧城市大赛自动合并）
    cluster_res = EventClusterer(config=config, db=db, use_llm_check=False).cluster_unassigned(
        curated_ids=new_curated_ids or None
    )

    # 5. 导出演示 ICS 日历
    target_ics = ics_path or (config.project_root / "data" / "deadlines.ics")
    ics_count = export_ics_file(db, target_ics)

    return {
        "inserted_curated": inserted_curated,
        "inserted_recycle": inserted_recycle,
        "created_groups": cluster_res.created_groups,
        "merged_groups": cluster_res.merged_into_existing,
        "ics_events": ics_count,
    }


def clear_demo_data(
    db: DatabaseManager,
    *,
    ics_path: Path | None = None,
) -> dict[str, int]:
    """一键清空所有演示与本地测试数据表，恢复干净生产状态。"""
    db.init_db()
    with db.session() as session:
        c_cnt = session.execute(delete(CuratedNotice)).rowcount or 0
        g_cnt = session.execute(delete(EventGroup)).rowcount or 0
        r_cnt = session.execute(delete(RawNotice)).rowcount or 0
        s_cnt = session.execute(delete(SourceState)).rowcount or 0

    if ics_path and ics_path.exists():
        ics_path.unlink(missing_ok=True)

    return {
        "deleted_curated": c_cnt,
        "deleted_groups": g_cnt,
        "deleted_raw": r_cnt,
        "deleted_states": s_cnt,
    }


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="演示数据注入与清空工具")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--seed", action="store_true", help="注入贴合深大土木语境的演示数据（幂等）")
    group.add_argument("--clear", action="store_true", help="清空数据库全部记录以进入正式运行")
    parser.add_argument("--db-url", type=str, default=None, help="可选覆盖数据库 URL")
    args = parser.parse_args(argv)

    config = load_config()
    db = DatabaseManager(args.db_url or config.database_url)
    ics_file = config.project_root / "data" / "deadlines.ics"

    if args.clear:
        res = clear_demo_data(db, ics_path=ics_file)
        print(
            f"[已清空] 删除精选通知 {res['deleted_curated']} 条、事件组 {res['deleted_groups']} 个、"
            f"原始通知 {res['deleted_raw']} 条、信源状态 {res['deleted_states']} 条。"
        )
        return 0

    res = seed_demo_data(db, config, ics_path=ics_file)
    print(
        f"[演示数据已就绪] 新增重要通知 {res['inserted_curated']} 条、回收站样本 {res['inserted_recycle']} 条、"
        f"事件组新建 {res['created_groups']} / 跨源合并 {res['merged_groups']}、导出 ICS 事件 {res['ics_events']} 条。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
