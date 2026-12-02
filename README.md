# NoiseCut · 降噪台

> **配置驱动的多源通知自动抓取、三级漏斗主动降噪筛选与个人日程工作台 —— 不再错过奖学金、重要学科竞赛、校招与教务截止**  
> **NoiseCut** automatically crawls configurable web/intranet/RSS sources to catch **scholarships, major competitions, campus recruiting, and academic deadlines**, cutting 85%+ daily noise via a 3-stage funnel (`L1 Meta -> L2 Weighted Rules -> L3 LLM Extraction`), clustering cross-source notices, syncing starred deadlines to your calendar, and pushing urgent `P0` alerts to mobile.

---

## 🎓 学生党能用 NoiseCut 做什么？（典型应用场景）

高校信息源分散在**校公文通、学院官网、学工部/研创网、教育基金会、各大竞赛官网**，每天混杂大量停水停电、物业公告与会议新闻。NoiseCut 专为需要高信号密度的学生人群打造：

* **💰 奖学金 / 助学金 / 评优不错过**：自动盯紧校公文通、学工部、学院官网与校友教育基金会，精准捕获**国家奖学金、国家励志奖学金、学业奖学金、企业/校友冠名奖助学金、困难补助与优秀毕业生评选**，自动拦截后勤停水、物业与日常行政简报等 85%+ 噪音。
* **🏆 重要学科竞赛与科研立项防漏报**：覆盖研创网（数模、智慧城市、AI、机器人、电赛等）、挑战杯、中国国际大学生创新大赛、“金种子”科研立项及各专业学科竞赛；跨源自动合并**官网总通知 + 校级转发 + 院内初审盖章截止**，以**最早到期的院内截止时间**作为主倒计时。
* **💼 校招双选会 / 企业宣讲 / 实习内推**：支持大一～研三 7 档年级动态调整紧急性，求职年级自动置顶秋招/春招双选会与头部企业宣讲，叠加细分专业相关性提权，同时绝不误删通用机会。
* **📅 推免保研 / 盲审答辩 & 自定义关注词预警**：任意重要通知一键星标即可自动排入月历网格与手机 `.ics` 日历，并在**截止前 48 小时推送提醒**；在「自定义关注词」添加 `奖学金`、`国奖`、`数模`、`暑期学校` 等词条后，高匹配新通知会触发**独立强提醒推送 + 打开网页专属预警弹窗**。

---

## ✨ 核心特性（Features）

1. **配置与代码彻底解耦，一键适配任意学校/行业**
   - 仅修改 `config/` 目录下的 YAML 与 Markdown 提示词（`site.yaml`、`sources.yaml`、`keywords.yaml`、`profile.yaml`、`prompts/`），即可将工作台定制为**高校教务竞赛监控、求职校招雷达、科研基金申报跟踪或垂直行业情报站**。
   - 仓库内置一套完整的**高校通知与学科竞赛预设模板**（含校园公文通 CAS 换票示例、VSB 博达高校站群示例、竞赛官网赛道示例），开箱即用。
2. **三级漏斗强力去日常化（85%+ 噪音自动拦截）**
   - **L1 列表元数据硬拦截（零详情页请求）**：基于发文单位/栏目黑白名单，在列表阶段直接拦截后勤停水、物业、日常行政通知。
   - **L2 本地正反向关键词加权与正则引擎**：采用最长优先跨度掩码匹配，精准识别奖学金/招聘会/比赛报名，强力扣分拦截“喜报、圆满落幕、徒步联谊、会议回顾”等日常水文。
   - **L3 LLM 语义精筛与防幻觉证据锚定**：支持 **DeepSeek** 或任意 OpenAI 兼容模型（无 API Key 时自动启用本地启发式回退模式 `rule-fallback`）；强制抽取多阶段起止/截止日期并摘录原文证据原句，自动剔除外院/非目标受众通知。
   - **已过滤日常回收站**：所有被拦截条目保留拦截原因与得分明细，支持前端随时查看并一键「↩ 捞回至待办」。
3. **跨平台同一事件聚合（Cross-Source Clustering）**
   - 自动将同一竞赛或事项在不同渠道（如官网总通知 + 校内转发 + 院内初审）归并为一张事件卡片，按时间轴并列展示各来源链接与附件，并以**最早到期的内部截止时间**为主倒计时。
4. **精细化个人注意力管理**
   - **⭐ 个人日历清单**：任意卡片点击星标即可按起止日期自动排入月历网格与日程清单，支持手动微调时间与备忘，并提供 RFC 5545 标准 `.ics` 订阅流（`?starred_only=true`）。
   - **🎓 年级与专业双维加权**：支持大一～研三 7 档年级动态重算紧急性，支持细分专业正向相关性提权（只加权不误删通用通知）。
   - **🎯 自定义关注词监控舱**：支持单词与空格组合词、可调时效窗口（默认屏蔽已截止与超期旧闻），高匹配新通知**单独强提醒推送**并在**打开网站时弹出独立预警弹窗**。
   - **🚫 不感兴趣软隐藏**：支持卡片级软隐藏与横向打勾恢复，不物理删除数据。
5. **无需常开电脑：水位线增量追平 + 多端严选推送**
   - 基于 URL Watermark 增量翻页回溯：电脑关机数天后开机联网会自动补齐漏抓通知；内网信源离线时优雅跳过，绝不阻塞公网信源。
   - 内置 **四重严选推送门禁**（7 天新近性锁 + 年级/专业 P0 严选 + 事件组去重单封汇总 + 星标 48h 临期死线预警），支持 **QQ 邮箱 SMTP（配合微信「QQ邮箱提醒」）**、**PushPlus**、**Server酱** 与 **企业微信机器人**。

---

## 🏗️ 系统架构流水线

```mermaid
flowchart TD
    S["多源插件化采集器 (config/sources.yaml)"] --> W["URL 水位线增量回溯 & 去重"]
    W --> L1["L1 列表元数据硬过滤 (零详情页请求)"]
    L1 -->|"命中黑名单单位/后勤词"| RB["已过滤日常回收站 (可一键捞回)"]
    L1 --> L2["L2 本地正反向关键词与正则打分"]
    L2 -->|"低于阈值 (喜报/回顾/日常)"| RB
    L2 -->|"达标: 按需抓取正文与附件"| L3["L3 DeepSeek / 本地回退精筛与起止时间抽取"]
    L3 -->|"外院/受众不符"| RB
    L3 --> CL["跨平台同事件聚合 (EventGroup)"]
    CL --> UI["离线零 CDN 本地工作台 (Web + ICS 日历)"]
    CL --> PUSH["四重严选推送门禁 -> 微信 / QQ邮箱 / 企微"]
```

---

## 🚀 一分钟快速启动（Quick Start）

### 1. 环境准备与安装依赖
需要 Python 3.10+（推荐 Python 3.11+）：
```powershell
git clone https://github.com/arcadiobohada194-cloud/NoiseCut.git
cd NoiseCut
pip install -r requirements.txt
```

### 2. 初始化环境变量
```powershell
Copy-Item .env.example .env
```
编辑 `.env` 按需填入（**注意：`.env` 已被 `.gitignore` 忽略，请勿提交至公开仓库**）：
* **开启 LLM 语义精筛（推荐 DeepSeek）**：填入 `DEEPSEEK_API_KEY=`（不填也可开箱使用本地规则回退模式）。
* **开启个人微信/移动端推送（任选其一，免企微管理员权限）**：
  * **方式 A（推荐）QQ 邮箱 + 微信自带「QQ邮箱提醒」**：网页版 QQ 邮箱开启 POP3/SMTP 获取 16 位授权码，填入 `SMTP_USER=` 与 `SMTP_PASSWORD=`，并在手机微信启用官方「QQ邮箱提醒」。
  * **方式 B PushPlus 微信直推**：在 [pushplus.plus](https://www.pushplus.plus/) 扫码获取 Token 填入 `PUSHPLUS_TOKEN=`。
  * **方式 C 企业微信群机器人 / Server酱**：填入 `WECOM_WEBHOOK_URL=` 或 `SERVERCHAN_SENDKEY=`。

### 3. 启动本地看板（支持注入演示数据预览）
想先体验完整交互（三源聚合、月历网格、回收站捞回、关注词弹窗），可先注入演示数据：
```powershell
python scripts/seed_demo.py --seed
```
然后直接双击根目录 **`start_dashboard.bat`**（或在终端执行 `python scripts/run_server.py`），浏览器将自动打开：
* **本地监控工作台**：`http://127.0.0.1:8000`
* **个人星标日历订阅**：`http://127.0.0.1:8000/api/calendar.ics?starred_only=true`
* **全量重要截止日历**：`http://127.0.0.1:8000/api/calendar.ics`

体验完毕后，可在网页顶部点击 **「清空模拟数据并同步真实通知」**（或运行 `python scripts/seed_demo.py --clear && python scripts/sync_once.py`）。

---

## 🛠️ 自定义你的专属监控台（Customization）

NoiseCut 采用配置驱动架构，只需调整 `config/` 目录即可适配任意校园或行业场景：

| 配置文件 | 作用 | 可自定义内容 |
| :--- | :--- | :--- |
| [`config/site.yaml`](config/site.yaml) | 站点品牌与 UI 文案 | 站点名称、顶栏代号（`eyebrow`）、副标题、推送发件人名称与日历名 |
| [`config/sources.yaml`](config/sources.yaml) | 抓取信源定义 | 启停开关、目标栏目 URL、分页模板、字符编码（`utf-8`/`gb18030`）、最大回溯页数 |
| [`config/keywords.yaml`](config/keywords.yaml) | L1/L2 降噪规则 | 单位黑白名单、正向意图/行业词权重、日常噪音反向惩罚词、日期/金额正则加分 |
| [`config/profile.yaml`](config/profile.yaml) | 目标受众画像 | 学校/组织、院系专业、关注主题、明确排除的无关人群 |
| [`config/prompts/`](config/prompts/) | LLM 筛选与聚合提示词 | 修改 `l3_extract.md` 与 `cluster_check.md` 即可切换领域判准与输出风格 |

> **扩展新采集器**：继承 [`app/collectors/base.py`](app/collectors/base.py) 中的 `BaseCollector` 实现 `fetch_list_page()` 与 `fetch_detail()`，并在 [`app/collectors/__init__.py`](app/collectors/__init__.py) 的 `COLLECTOR_REGISTRY` 注册即可自动获得增量水位线回溯与三级漏斗能力。

---

## ⏰ Windows 开机 / 休眠唤醒无黑框自动同步

无需一直开着命令窗口！在项目根目录执行：
```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1
```
注册后将使用 `pythonw.exe` 后台静默运行（日志写入 `logs\auto_sync.log`），支持：
1. **开机登录自动触发**（延迟 30 秒等待连网）；
2. **睡眠/休眠唤醒自动触发**（合盖打开自动补抓）；
3. **开机期间每 3 小时定期巡检**。

查看状态或卸载任务：
```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Status
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Unregister
```

---

## 🧪 开发自测与规则评测

```powershell
# 运行全套单元测试
pytest -v

# 运行 L1 + L2 本地规则准确率与召回率评测
python scripts/eval_rules.py
```

---

## 📄 License

本项目基于 [MIT License](LICENSE) 开源。
