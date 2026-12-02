# NoiseCut · 降噪台

> **配置驱动的通用多源信息自动抓取、三级漏斗主动降噪与个人日程预警工作台 —— 从分散的网页、内网与 RSS 中提炼高价值信号，自动拦截 85%+ 日常噪音**  
> **NoiseCut** is a general-purpose, config-driven information radar and active noise-cutting workbench. Crawl any websites, intranets, or RSS feeds, cut 85%+ daily noise via a 3-stage funnel (`L1 Meta -> L2 Weighted Rules -> L3 LLM Extraction`), cluster cross-source updates, sync starred deadlines to your calendar, and push urgent `P0` alerts to mobile.

---

## 🌐 适用场景：任何人都可以打造专属信息降噪台

无论你关注的信号分散在**公开网站栏目、需要认证的内部公告系统还是 RSS 订阅源**，NoiseCut 都可以通过修改 `config/` 配置文件与提示词，快速定制为你的个人或团队专属监控雷达：

* **🏛️ 政务政策 / 招投标 / 资质申报**：持续追踪政府门户公告、采购招投标信息与行业协会补贴申报，自动滤除日常新闻与会议通稿，精准提取申报起止与截止节点。
* **💼 求职招聘 / 考公考编 / 行业情报**：聚合企业官网校招社招、人社/事业单位招录公告与行业政策动态，按目标岗位/地区剔除无关条文，重要更新按关注词直推手机。
* **🔬 科研基金 / 学术会议（CFP）**：盯紧国家/省市自然科学基金申报、科研立项通知与学术会议征稿/截稿日期，跨源归集并一键同步个人 `.ics` 日历。
* **💻 开发者 / 安全运维 / 金融财经**：订阅框架版本发布、CVE 安全漏洞通告、监管机构或交易所公告，命中自定义高优关键词时即时弹出预警并推送。
* **🎓 高校学生（仓库内置开箱示例模板）**：仓库默认附带一套完整校园模板，可直接用于自动抓取**奖学金/助学金评定、重要学科竞赛（数模/挑战杯/国创赛等）、校招双选会与教务保研截止**，并跨源合并官网总通知、校级转发与院内初审截止。

---

## ✨ 核心特性（Features）

1. **配置与代码彻底解耦，一键适配任意领域与行业**
   - 核心引擎完全领域无关；仅需修改 `config/` 目录下的 YAML 与 Markdown 提示词（`site.yaml`、`sources.yaml`、`keywords.yaml`、`profile.yaml`、`prompts/`），即可适配政务、招聘、科研、安全、财经或校园等任意信息监控场景。
   - 仓库内附带一套完整的预设模板（含 SSO 认证内网抓取、常见高校/机构站群模板及垂直赛事网站模板），可按需启用、修改或替换为您自己的信源与采集器。
2. **三级漏斗强力降噪（85%+ 噪音自动拦截）**
   - **L1 列表元数据硬拦截（零详情页请求）**：基于发文机构/栏目/来源黑白名单，在列表阶段直接拦截行政琐事、后勤维护等无关信息。
   - **L2 本地正反向关键词加权与正则引擎**：采用最长优先跨度掩码匹配，精准识别高价值意向信号（如申报、招标、发布、报名等），同时对“回顾、表彰、日常简报”等水文自动扣分过滤。
   - **L3 LLM 语义精筛与防幻觉证据锚定**：支持 **DeepSeek** 或任意 OpenAI 兼容模型（无 API Key 时自动启用本地启发式回退模式 `rule-fallback`）；强制抽取多阶段起止/截止日期并摘录原文证据原句，自动剔除受众或领域不符的条目。
   - **已过滤日常回收站**：所有被拦截条目保留拦截原因与得分明细，支持前端随时查看并一键「↩ 捞回至待办」。
3. **跨平台同一事件聚合（Cross-Source Clustering）**
   - 自动将同一事件在不同渠道的发布内容（如官网总公告 + 二级转发 + 落地截止通知）归并为一张事件卡片，按时间轴并列展示各来源链接与附件，并以**最早到期的关键截止时间**为主倒计时。
4. **精细化个人注意力管理**
   - **⭐ 个人日历清单**：任意卡片点击星标即可按起止日期自动排入月历网格与日程清单，支持手动微调时间与备忘，并提供 RFC 5545 标准 `.ics` 订阅流（`?starred_only=true`）。
   - **🎛️ 受众画像与维度加权**：支持通过画像与规则对不同受众角色和细分方向做正向相关性提权（内置高校示例模板支持 7 档年级与细分专业动态加权，且只提权不误删通用信息）。
   - **🎯 自定义关注词监控舱**：支持单词与空格组合词、可调时效窗口（默认屏蔽已截止与超期旧闻），高匹配新通知**单独强提醒推送**并在**打开网站时弹出独立预警弹窗**。
   - **🚫 不感兴趣软隐藏**：支持卡片级软隐藏与横向打勾恢复，不物理删除数据。
5. **无需常开电脑：水位线增量追平 + 多端严选推送**
   - 基于 URL Watermark 增量翻页回溯：电脑关机数天后开机联网会自动补齐漏抓通知；需登录或内网受限的信源离线时优雅跳过，绝不阻塞其它公开信源。
   - 内置 **四重严选推送门禁**（7 天新近性锁 + 受众画像 P0 严选 + 事件组去重单封汇总 + 星标 48h 临期死线预警），支持 **QQ 邮箱 SMTP（配合微信「QQ邮箱提醒」）**、**PushPlus**、**Server酱** 与 **企业微信机器人**。

---

## 🏗️ 系统架构流水线

```mermaid
flowchart TD
    S["多源插件化采集器 (config/sources.yaml)"] --> W["URL 水位线增量回溯 & 去重"]
    W --> L1["L1 列表元数据硬过滤 (零详情页请求)"]
    L1 -->|"命中黑名单来源/噪音词"| RB["已过滤日常回收站 (可一键捞回)"]
    L1 --> L2["L2 本地正反向关键词与正则打分"]
    L2 -->|"低于阈值 (回顾/简报/无关日常)"| RB
    L2 -->|"达标: 按需抓取正文与附件"| L3["L3 DeepSeek / 本地回退精筛与起止时间抽取"]
    L3 -->|"领域或目标受众不符"| RB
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

NoiseCut 采用配置驱动架构，只需调整 `config/` 目录即可适配任意个人、团队或行业监控场景：

| 配置文件 | 作用 | 可自定义内容 |
| :--- | :--- | :--- |
| [`config/site.yaml`](config/site.yaml) | 站点品牌与 UI 文案 | 站点名称、顶栏代号（`eyebrow`）、副标题、推送发件人名称与日历名 |
| [`config/sources.yaml`](config/sources.yaml) | 抓取信源定义 | 启停开关、目标栏目 URL、分页模板、字符编码（`utf-8`/`gb18030`）、最大回溯页数 |
| [`config/keywords.yaml`](config/keywords.yaml) | L1/L2 降噪规则 | 来源黑白名单、正向高优词权重、日常噪音反向惩罚词、日期/金额正则加分 |
| [`config/profile.yaml`](config/profile.yaml) | 目标受众与领域画像 | 身份角色、组织机构、关注主题、明确排除的无关人群或领域 |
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
