# 校园与竞赛通知自动抓取及筛选平台设计规范 (DESIGN.md)

## 1. 项目目标与定位
针对**深圳大学校园公文通、深圳大学土木与交通工程学院官网、中国研究生创新实践系列大赛管理平台（研创网）及微信公众号（深大土木与交通工程学院校友会等）**，构建一套“不用常开电脑、开机/唤醒自动增量追平、自动剔除日常噪音、仅保留重要学校通知与比赛通知”的自动化抓取与智能筛选平台。

### 已锁定技术选型参数
1. **运行模式**：个人电脑本地优先（支持水位线 Watermark 增量回溯追平 + Windows 任务计划开机/唤醒静默运行），代码采用 `FastAPI + SQLite` 标准分层以便后续平滑迁移上云推广。
2. **目标受众画像**：`深圳大学 · 土木与交通工程学院 · 本科生 + 研究生双兼顾`。
3. **大模型接口**：默认采用 **DeepSeek API**（`https://api.deepseek.com`，模型 `deepseek-chat`，OpenAI SDK 兼容模式），同时保留切换 Gemini 等 OpenAI 兼容接口的配置能力。
4. **消息触达方案**：优先实现 **企业微信群机器人 Webhook**（配合企业微信「微信插件」直接弹窗至个人微信聊天列表），同时支持 **PushPlus / Server酱** 与 **`.ics` 日历订阅流**。

---

## 2. 四大目标信源采集规范

| 信源标识 | 目标平台与入口 | 关键技术细节 |
| :--- | :--- | :--- |
| `szu_board` | 深圳大学校园公文通 (`https://www1.szu.edu.cn/board/` / `infolist.asp`) | 校园网内网限制；老旧 ASP 页面多为 `GB2312/GBK` 编码，须使用 `gb18030` 解码防生僻字乱码；解析列表提取 `[类别]`、`[发文单位]`、`[标题]`、`view.asp?id=xxx` 链接及日期；若当前不在校园网环境（连接超时），应优雅降级跳过并记录状态，绝不阻塞其余公网信源。 |
| `szu_ce` | 深大土木与交通工程学院 (`https://ce.szu.edu.cn/`) | 公网直连；博达站群（VSB）静态 `.htm` 页面；覆盖通知公告、参赛信息、学生工作等核心栏目；解析正文与 `.pdf/.doc/.docx/.xls/.xlsx/.zip` 附件直链。 |
| `cpipc` | 中国研究生创新实践系列大赛 (`https://cpipc.acge.org.cn/`) | 公网直连；优先请求资讯公告 JSON 接口（带合规 `Referer`/`User-Agent`），预留 Playwright 无头浏览器兜底扩展点；覆盖全站总通知并对智慧城市、数学建模、人工智能、能源装备、工程建造等理工赛道加权。 |
| `wechat_rss` | 公众号：深大土木与交通工程学院校友会 等 | 对接本地轻量 `we-mp-rss` / `wewe-rss` 输出的标准 RSS / Atom / JSON Feed；解析全文 HTML 为干净文本，并检测订阅源空返回或登录态失效异常。 |

---

## 3. 三级漏斗筛选架构（借鉴 Touxian + AIHOT）

1. **L1 列表级元数据硬过滤（零详情页请求）**：
   - 拦截公文通后勤保障部、安全保卫部、工会、离退休办、附属中小学等明显无关发文单位。
   - 对土木与交通工程学院、研究生院、教务部、学生部、校团委、创新创业教育中心等核心单位赋予基础加分。
2. **L2 本地正反向关键词加权与正则打分（`config/keywords.yaml`）**：
   - `Score = Σ(正向词权重) - Σ(反向词惩罚) + 正则加成`。
   - **正向词**：动作词（报名、申报、选拔、评选、征集、立项、指南等）、竞赛科创词（竞赛、大赛、金种子、挑战杯、荔园挑战、结构设计、BIM、CIM、数学建模、智慧城市等）、学校核心利益词（奖学金、助学金、评优、推免、访学、交流项目、资助、补贴、答辩、开题、选课等）。
   - **反向词（强扣分拦截日常信息）**：赛后宣传词（喜报、圆满结束、圆满落幕、成功举办、活动回顾、精彩瞬间、斩获、荣获等）、日常活动与后勤词（停水、停电、封路、徒步、联谊、茶话会、党日活动回顾、例行卫生检查等）。
   - **正则加成**：匹配明确截止日期、报名方式、附件字样。
   - 仅当 `Score >= threshold` 时才拉取详情页正文并送入 L3；低分条目仅存标题与拦截原因至本地“已过滤日常回收站”备查。
3. **L3 DeepSeek 语义精筛、身份匹配与原文证据抽取**：
   - 校验是否为真正需要关注/行动的通知，校验受众是否兼容“深大土木本科/研究生”（排除仅限外院特定专业如“仅限医学部临床医学申报”的通知）。
   - 强制输出 JSON 结构：`is_important`、`priority` (`P0`/`P1`/`P2`)、`category` (`学科竞赛`/`奖助评优`/`教务科研`/`国际交流`/`其他重要`)、`summary`、`target_audience`、`deadlines`（多阶段时间节点数组，归一化为 `YYYY-MM-DD HH:MM`）、`evidence_quote`（必须摘录原文原句防幻觉）。
4. **跨平台同一通知/赛事聚合（借鉴 AIHOT）**：
   - 将国赛通知、校公文通转发通知、土木学院初审通知聚合至同一 `EventGroup`，以最早到期的院内/校内截止时间作为主倒计时。

---

## 4. 目录结构约定
```text
NoiseCut/
├── DESIGN.md
├── LICENSE
├── README.md
├── requirements.txt
├── .env.example
├── config/
│   ├── site.yaml
│   ├── profile.yaml
│   ├── sources.yaml
│   ├── keywords.yaml
│   └── prompts/
│       ├── l3_extract.md
│       └── cluster_check.md
├── app/
│   ├── config_loader.py
│   ├── db/
│   │   ├── cleanup_titles.py
│   │   ├── models.py
│   │   └── session.py
│   ├── collectors/
│   │   ├── base.py
│   │   ├── szu_auth.py
│   │   ├── szu_board.py
│   │   ├── szu_ce.py
│   │   ├── cpipc.py
│   │   └── wechat_rss.py
│   ├── pipeline/
│   │   ├── grade_profile.py
│   │   ├── l1_meta_filter.py
│   │   ├── l2_rule_scorer.py
│   │   ├── llm_client.py
│   │   ├── l3_llm_extractor.py
│   │   ├── cluster.py
│   │   └── sync_service.py
│   ├── notifier/
│   │   ├── dispatcher.py
│   │   ├── email_smtp.py
│   │   ├── wecom_bot.py
│   │   ├── wechat_push.py
│   │   └── ics_feed.py
│   └── api/
│       └── main.py
├── web/
├── scripts/
│   ├── sync_once.py
│   ├── run_server.py
│   ├── seed_demo.py
│   ├── eval_rules.py
│   └── register_task.ps1
└── tests/
```
