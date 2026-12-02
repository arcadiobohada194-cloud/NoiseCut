"""L1 + L2 本地规则筛选引擎离线评测脚本。

内置 28 条贴合深大公文通、深大土木与交通工程学院官网、研创网及校友会公众号真实语境的标注样本集，
运行后输出准确率、精确率、召回率、F1 及逐条得分与命中规则诊断。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.collectors.base import FetchedNotice
from app.config_loader import load_config
from app.pipeline.l1_meta_filter import L1MetaFilter
from app.pipeline.l2_rule_scorer import L2RuleScorer


@dataclass
class EvalSample:
    sample_id: str
    expected_keep: bool
    source_id: str
    channel: str
    department: str
    title: str
    summary_snippet: str = ""
    note: str = ""


EVAL_DATASET: list[EvalSample] = [
    # ======================== 正样本（14 条：必须全部召回） ========================
    EvalSample(
        sample_id="POS-01",
        expected_keep=True,
        source_id="wechat_rss",
        channel="深大土木与交通工程学院校友会",
        department="深大土木与交通工程学院校友会",
        title="基金会 | 2026年正中关爱助学金评选通知",
        summary_snippet="面向土木与交通工程学院家庭经济困难全日制学生，资助标准5000元/人，申报截止4月15日，请提交申请表。",
        note="校友会/基金会核心助学金通知",
    ),
    EvalSample(
        sample_id="POS-02",
        expected_keep=True,
        source_id="szu_ce",
        channel="参赛信息",
        department="土木与交通工程学院",
        title="关于开展2026年土木与交通工程学院“金种子”创新创业项目选拔申报的通知",
        summary_snippet="请各团队于2026年3月25日前按附件1要求提交申报书。",
        note="学院金种子创新创业选拔",
    ),
    EvalSample(
        sample_id="POS-03",
        expected_keep=True,
        source_id="cpipc",
        channel="研创网资讯|智慧城市",
        department="中国研究生创新实践系列大赛组委会",
        title="第十二届中国研究生智慧城市技术与创意设计大赛参赛报名通知",
        summary_snippet="本届大赛报名时间截至2026年7月20日，欢迎各高校研究生组队通过系统填报参赛。",
        note="研创网智慧城市重点赛道",
    ),
    EvalSample(
        sample_id="POS-04",
        expected_keep=True,
        source_id="szu_board",
        channel="学生活动",
        department="校团委",
        title="关于举办深圳大学2026年“荔园挑战”创新创业大赛院内初审与作品征集的通知",
        summary_snippet="作品提交截止2026年4月10日，详见附件1报名方式。",
        note="校级荔园挑战/挑战杯选拔",
    ),
    EvalSample(
        sample_id="POS-05",
        expected_keep=True,
        source_id="szu_board",
        channel="教务教学",
        department="教务部",
        title="关于做好2027届本科生推荐免试攻读研究生（推免）资格认定与申请工作的通知",
        summary_snippet="请符合条件的本科生在截止时间前完成系统填报。",
        note="本科生推免保研核心通知",
    ),
    EvalSample(
        sample_id="POS-06",
        expected_keep=True,
        source_id="szu_ce",
        channel="参赛信息",
        department="土木与交通工程学院",
        title="土木与交通工程学院2026年全国大学生结构设计竞赛校内选拔赛报名指南",
        summary_snippet="面向全院本科生及研究生开放报名，报名入口见附件1。",
        note="土木王牌学科竞赛：结构设计竞赛",
    ),
    EvalSample(
        sample_id="POS-07",
        expected_keep=True,
        source_id="szu_board",
        channel="研究生培养",
        department="研究生院",
        title="关于2026年春季硕士学位论文盲审送审、开题报告及答辩工作安排的通知",
        summary_snippet="请各位研究生于5月10日前完成论文盲审材料提交。",
        note="研究生学位论文盲审与答辩硬节点",
    ),
    EvalSample(
        sample_id="POS-08",
        expected_keep=True,
        source_id="cpipc",
        channel="研创网资讯|数学建模",
        department="中国研究生创新实践系列大赛组委会",
        title="第二十三届中国研究生数学建模竞赛报名及缴费通知",
        summary_snippet="报名截止9月15日，参赛队伍需登录研创网官网完成注册缴费。",
        note="研创网数学建模竞赛",
    ),
    EvalSample(
        sample_id="POS-09",
        expected_keep=True,
        source_id="szu_board",
        channel="国际交流",
        department="国际交流与合作部",
        title="关于2026年秋季学期海外高校交换生及短期访学项目申报与资助的通知",
        summary_snippet="入选学生可申请最高2万元专项资助，申报截止3月30日。",
        note="国际交流访学与资助",
    ),
    EvalSample(
        sample_id="POS-10",
        expected_keep=True,
        source_id="szu_board",
        channel="奖助学金",
        department="学生部",
        title="关于开展2025-2026学年国家励志奖学金及腾讯创始人创新奖学金评选的通知",
        summary_snippet="请各学院组织学生申请，详见附件2评审办法。",
        note="校级重磅奖学金评选",
    ),
    EvalSample(
        sample_id="POS-11",
        expected_keep=True,
        source_id="szu_ce",
        channel="通知公告",
        department="土木与交通工程学院",
        title="关于申报2026年大学生创新创业训练计划（大创）立项及中期考核的通知",
        summary_snippet="国家级、省级及校级大创项目立项申报开启，提交材料截止4月20日。",
        note="大创项目立项与中期考核",
    ),
    EvalSample(
        sample_id="POS-12",
        expected_keep=True,
        source_id="cpipc",
        channel="研创网资讯|人工智能",
        department="中国研究生创新实践系列大赛组委会",
        title="第八届中国研究生人工智能创新大赛赛题发布与报名启动通知",
        summary_snippet="本次大赛开放智能建造与智慧交通企业赛道，报名入口现已开启。",
        note="研创网人工智能创新大赛",
    ),
    EvalSample(
        sample_id="POS-13",
        expected_keep=True,
        source_id="szu_board",
        channel="教务教学",
        department="教务部",
        title="关于2026年春季学期本科生选课、缓考申请及学分认定工作的通知",
        summary_snippet="请需办理缓考和跨专业选课的同学按规定时间提交申请。",
        note="本科教务选课与缓考关键节点",
    ),
    EvalSample(
        sample_id="POS-14",
        expected_keep=True,
        source_id="wechat_rss",
        channel="深大土木与交通工程学院校友会",
        department="深大土木与交通工程学院校友会",
        title="校友会 | 2026年土木建工校友企业春季专场招聘及实习生招募通知",
        summary_snippet="18家校友企业面向深大土木本科及研究生提供暑期实习与全职岗位，简历发送至邮箱报名。",
        note="面向本院的校友企业专场招聘实习",
    ),
    EvalSample(
        sample_id="POS-15",
        expected_keep=True,
        source_id="szu_board",
        channel="就业信息",
        department="招生就业指导中心",
        title="关于举办深圳大学2026届土木建工与智能建造秋季大型双选招聘会的通知",
        summary_snippet="举办时间2026年11月28日14:00-17:30，深铁集团、中建、中交等60余家重点用人单位现场接收简历。",
        note="校级大型双选招聘会",
    ),
    EvalSample(
        sample_id="POS-16",
        expected_keep=True,
        source_id="szu_ce",
        channel="就业招聘",
        department="土木与交通工程学院",
        title="中建三局华南公司2026校园招聘深大土木专场宣讲会及现场面试通知",
        summary_snippet="面向土木工程、交通工程、工程管理本硕毕业生，现场投递简历优先安排复试。",
        note="重点土建央企专场宣讲会",
    ),
    EvalSample(
        sample_id="POS-17",
        expected_keep=True,
        source_id="szu_board",
        channel="奖助学金",
        department="研究生院",
        title="关于开展2026年研究生国家奖学金及学业奖学金申请评审工作的通知",
        summary_snippet="申请时间11月25日至12月5日，硕士国家奖学金2万元/人，请登录系统填报材料。",
        note="研究生国家奖学金与学业奖学金申请",
    ),
    # ======================== 负样本（14 条：日常噪音必须拦截） ========================
    EvalSample(
        sample_id="NEG-01",
        expected_keep=False,
        source_id="wechat_rss",
        channel="深大土木与交通工程学院校友会",
        department="深大土木与交通工程学院校友会",
        title="11月16日！深大土木校友会2025年梧桐山秋季徒步联谊活动报名啦",
        summary_snippet="秋高气爽，欢迎各位校友携亲友报名参加11月16日梧桐山徒步联谊与聚餐活动。",
        note="典型日常噪音：校友徒步联谊（含报名和日期，考验反向权重）",
    ),
    EvalSample(
        sample_id="NEG-02",
        expected_keep=False,
        source_id="szu_ce",
        channel="学院新闻",
        department="土木与交通工程学院",
        title="【喜报】我院学子在第十七届全国大学生结构设计竞赛中斩获全国一等奖！",
        summary_snippet="热烈祝贺我院代表队在比赛中勇夺佳绩，展现了土木学子的卓越风采。",
        note="典型赛后宣传噪音：喜报（含正赛名，考验反向强惩罚）",
    ),
    EvalSample(
        sample_id="NEG-03",
        expected_keep=False,
        source_id="szu_board",
        channel="后勤服务",
        department="后勤保障部",
        title="关于粤海校区南区教学楼及宿舍片区周末停水检修的通知",
        summary_snippet="因市政供水管道维护，南区将于本周六8:00-18:00暂停供水。",
        note="典型后勤噪音：南区停水通知（应由 L1 直接拦截）",
    ),
    EvalSample(
        sample_id="NEG-04",
        expected_keep=False,
        source_id="szu_ce",
        channel="党建园地",
        department="土木与交通工程学院",
        title="土木与交通工程学院教工第一党支部开展主题党日学习活动回顾",
        summary_snippet="党员同志交流学习心得，本次主题党日活动顺利举行并圆满结束。",
        note="典型党建回顾噪音：党日学习回顾",
    ),
    EvalSample(
        sample_id="NEG-05",
        expected_keep=False,
        source_id="szu_board",
        channel="校园快讯",
        department="研究生院",
        title="热烈祝贺！我校在2025年中国研究生数学建模竞赛中荣获多项国家级一等奖",
        summary_snippet="近日竞赛颁奖典礼圆满落幕，我校学子斩获佳绩。",
        note="校级获奖宣传喜报",
    ),
    EvalSample(
        sample_id="NEG-06",
        expected_keep=False,
        source_id="wechat_rss",
        channel="深大土木与交通工程学院校友会",
        department="深大土木与交通工程学院校友会",
        title="2025年“土木杯”校友篮球赛圆满落幕，赛场精彩瞬间回顾",
        summary_snippet="感谢各位校友积极参与，一起回顾本次篮球赛的精彩瞬间与联谊聚餐。",
        note="日常文体活动回顾：校友篮球赛",
    ),
    EvalSample(
        sample_id="NEG-07",
        expected_keep=False,
        source_id="szu_board",
        channel="校园安全",
        department="安全保卫部",
        title="关于丽湖校区部分路段施工临时封路及交通管制的通告",
        summary_snippet="请过往车辆绕行。",
        note="L1 黑名单单位：安全保卫部封路通告",
    ),
    EvalSample(
        sample_id="NEG-08",
        expected_keep=False,
        source_id="szu_board",
        channel="工会动态",
        department="校工会",
        title="校工会关于举办2026年教职工春季健步走暨趣味运动会的通知",
        summary_snippet="欢迎全校工会会员教职工踊跃报名参与。",
        note="L1 黑名单单位：校工会健步走",
    ),
    EvalSample(
        sample_id="NEG-09",
        expected_keep=False,
        source_id="szu_board",
        channel="附中动态",
        department="附属中学",
        title="深大附属中学关于2026年春季校园开放日及高三家长会安排的通知",
        summary_snippet="欢迎家长届时莅临。",
        note="L1 黑名单单位：附属中学家长会",
    ),
    EvalSample(
        sample_id="NEG-10",
        expected_keep=False,
        source_id="wechat_rss",
        channel="深大土木与交通工程学院校友会",
        department="深大土木与交通工程学院校友会",
        title="校友会 | 茶话会精彩回顾：土木学院88级校友返校座谈会顺利举行",
        summary_snippet="老同学们欢聚一堂，活动圆满结束，共叙同窗情谊。",
        note="校友返校茶话会回顾",
    ),
    EvalSample(
        sample_id="NEG-11",
        expected_keep=False,
        source_id="cpipc",
        channel="研创网资讯|智慧城市",
        department="中国研究生创新实践系列大赛组委会",
        title="第十一届中国研究生智慧城市技术与创意设计大赛决赛闭幕式圆满结束",
        summary_snippet="本届大赛圆满落幕，各参赛队伍在颁奖典礼上风采展示。",
        note="研创网赛后闭幕式回顾（含高权重赛事词，必须靠反向词拦截）",
    ),
    EvalSample(
        sample_id="NEG-12",
        expected_keep=False,
        source_id="szu_board",
        channel="后勤服务",
        department="后勤保障部",
        title="关于开展2026年春季校园灭蚊消杀及学生宿舍例行卫生检查的通知",
        summary_snippet="请同学们关好门窗配合消杀工作。",
        note="L1 拦截：后勤消杀与卫生检查",
    ),
    EvalSample(
        sample_id="NEG-13",
        expected_keep=False,
        source_id="szu_board",
        channel="医疗服务",
        department="校医院",
        title="校医院关于2026年春季流感疫苗自费接种预约及义诊活动的通知",
        summary_snippet="师生可通过公众号预约自费接种。",
        note="L1 拦截：校医院疫苗义诊",
    ),
    EvalSample(
        sample_id="NEG-14",
        expected_keep=False,
        source_id="szu_ce",
        channel="学生活动",
        department="土木与交通工程学院",
        title="土木与交通工程学院2026年“迎新晚会”文艺汇演精彩瞬间与活动回顾",
        summary_snippet="整场晚会圆满落幕，精彩回顾照片持续放送。",
        note="日常文艺晚会回顾",
    ),
]


def _configure_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def run_evaluation(verbose: bool = True) -> dict[str, float]:
    config = load_config()
    l1 = L1MetaFilter(config.keywords)
    l2 = L2RuleScorer(config.keywords)

    tp = fp = tn = fn = 0
    rows: list[str] = []

    for sample in EVAL_DATASET:
        notice = FetchedNotice(
            source_id=sample.source_id,
            channel=sample.channel,
            department=sample.department,
            title=sample.title,
            url=f"https://example.local/eval/{sample.sample_id}",
            summary_snippet=sample.summary_snippet,
        )
        l1_res = l1.evaluate(notice)
        if not l1_res.passed:
            predicted_keep = False
            stage = "L1拦截"
            score_str = "N/A"
            detail = l1_res.reason
        else:
            l2_res = l2.score(
                notice,
                l1_bonus=l1_res.score_bonus,
                l1_rules=l1_res.matched_rules,
            )
            predicted_keep = l2_res.passed
            stage = "L2放行" if l2_res.passed else "L2拦截"
            score_str = f"{l2_res.score:+.0f}/{l2_res.threshold:.0f}"
            detail = ", ".join(l2_res.hits)

        if sample.expected_keep and predicted_keep:
            tp += 1
            verdict = "OK(TP)"
        elif not sample.expected_keep and not predicted_keep:
            tn += 1
            verdict = "OK(TN)"
        elif not sample.expected_keep and predicted_keep:
            fp += 1
            verdict = "ERR(FP)"
        else:
            fn += 1
            verdict = "ERR(FN)"

        rows.append(
            f"[{sample.sample_id}] {verdict:<7} | 期望:{'保留' if sample.expected_keep else '拦截'} "
            f"| 判定:{stage:<5} ({score_str:<8}) | {sample.title}\n"
            f"         命中明细: {detail}"
        )

    total = len(EVAL_DATASET)
    accuracy = (tp + tn) / total if total else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    if verbose:
        print("=" * 100)
        print(f"L1 + L2 本地规则引擎评测报告（样本总数: {total}，正样本: {tp + fn}，负样本: {tn + fp}）")
        print("=" * 100)
        for line in rows:
            print(line)
        print("-" * 100)
        print(
            f"指标汇总 -> Accuracy: {accuracy * 100:.2f}% | Precision: {precision * 100:.2f}% "
            f"| Recall: {recall * 100:.2f}% | F1: {f1 * 100:.2f}%"
        )
        print(f"混淆矩阵 -> TP={tp}, TN={tn}, FP={fp}, FN={fn}")
        print("=" * 100)

    return {
        "total": float(total),
        "tp": float(tp),
        "tn": float(tn),
        "fp": float(fp),
        "fn": float(fn),
        "accuracy": accuracy,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def main() -> int:
    _configure_stdio()
    metrics = run_evaluation(verbose=True)
    if metrics["recall"] < 1.0 or metrics["accuracy"] < 0.95:
        print("评测未达标：要求正样本召回率 100% 且总体准确率 >= 95%。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
