# NoiseCut（降噪台）· 前端视觉设计规范（方案 C：赛博遥测监控指挥舱）

> 本文档为前端专属视觉规范，独立于根目录的系统架构文档 `../DESIGN.md`。
> 视觉融合自 MotionSites 免费模板：**Cyber Layer**（纯黑舞台 + 猩红竖纹矩阵 + 高对比遥测数据条）+ **Ai runtime**（点阵底纹 + 暖金/玫瑰金微辉光 + 硬核等宽 KPI）+ **Signal Id**（青金双色同心光环徽章 + 精密线框排版）。

---

## 1. 视觉基调与氛围（Visual Theme & Atmosphere）

- **默认主题**：深黑赛博遥测暗黑指挥舱（Dark-First），并保留高对比工程蓝图浅色模式（`[data-theme="light"]`）一键切换。
- **材质与纹理**：
  - 哑光深黑底色 `#050507` 叠加 `22px × 22px` 精密工程点阵底纹（Dot Matrix）。
  - 顶部右上角融入克制的猩红竖条信号矩阵（Crimson Matrix）与微弱径向雷达辉光（红/琥珀双温区），零外部图片与 CDN 依赖。
- **核心原则**：所有常规容器保持冷峻锐利的深黑线框秩序（`1px solid #23232b`），把高饱和**猩红 `#ef233c`** 与**脉冲光效**精准集中于 `P0 紧急告警`、`7 天临期截止` 与「立即同步」主控动作。

---

## 2. 色彩系统（Color Palette & Roles）

### 暗黑指挥舱（默认 `:root`）
| Token | 色值 | 语义角色 |
| :--- | :--- | :--- |
| `--bg` | `#050507` | 全局哑光黑底 |
| `--surface` | `#0c0c10` | 主面板、卡片、弹窗底色 |
| `--surface-subtle` | `#121218` | 嵌套输入区、次级标签、悬浮层 |
| `--surface-elevated` | `#181820` | 按钮/卡片 Hover 抬升层 |
| `--border` | `#23232b` | 1px 工程结构细线 |
| `--border-strong` | `#3a3a46` | 强调边框、Hover 线框 |
| `--text` | `#f4f4f6` | 主标题、核心指标数字 |
| `--text-secondary` | `#c4c4cf` | 正文摘要、次级标签 |
| `--text-muted` | `#848494` | 元数据、时间戳、辅助说明 |
| `--primary` | `#ef233c` | 赛博猩红主控 CTA、P0 角标与雷达高亮 |
| `--primary-hover` | `#ff3b53` | 主按钮 Hover |
| `--accent-cyan` | `#22d3ee` | 原文链接、恢复/捞回动作、遥测徽章 |
| `--accent-amber` | `#f59e0b` | 个人星标、P1 重要、引擎名称高亮 |
| `--accent-emerald` | `#10b981` | 在线信源心跳灯、拦截率、已完成 |

### 工程蓝图浅色（`[data-theme="light"]`）
- 纸白工程画布 `#f3f4f7` + 点阵底纹 `rgba(15,23,42,0.08)` + 纯白锐利线框卡片 `#ffffff`（`#d4d7e0` 边框），延续相同的猩红 `#dc2626` / 青蓝 `#0284c7` / 琥珀 `#d97706` 遥测信号语义。

---

## 3. 排版与等宽数字规范（Typography）

- **正文字体栈**：`"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif`（零外链，系统原生高清）。
- **等宽遥测字体栈**：`--font-mono: "JetBrains Mono", "Geist Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`，对所有 KPI 数值、截止日期时间（`YYYY-MM-DD HH:MM`）、倒计时、L1/L2/L3 拦截数、规则得分与信源编号强制启用 `font-variant-numeric: tabular-nums`。
- **微标签（Eyebrow）**：`11px`、等宽大写、`letter-spacing: 0.1em`，用于标注模块遥测代号（如 `ACTIVE_FILTER // NOISECUT`、`CURATED_EVENTS`、`URGENT_7D_ALERT`）。

---

## 4. 核心组件样式规约（Components）

1. **顶部指挥舱 Header**：右侧叠加猩红竖纹矩阵，左侧搭载 `Signal Id` 风格青金双色同心光环徽章（中心呼吸雷达点）；主操作「立即同步」采用带猩红辉光的胶囊按钮，其余操作采用线性 SVG + 暗色描边胶囊。
2. **四列共享线框 KPI 遥测条**：用 `1px` 共享边框拼接为整体仪表条；「7 天内临期截止」独享微弱猩红渐变告警底与脉冲状态灯。
3. **战术索引 Tabs**：`[01]` ～ `[04]` 编号方正战术切换栏，激活项带猩红（或星标日历专属琥珀金）高亮框。
4. **通知卡片**：
   - `P0` 卡片配备 `Cyber Layer` 标志性**猩红 L 型四角瞄准线**（左上/右下 `2px solid #ef233c`）与微暗红渐变底。
   - `P1` / `P2` 采用克制左色条与清晰结构线。
   - 原文证据块采用终端引用条（深黑底 + `2px` 猩红左竖线 + `[原文证据]` 等宽标签）。
5. **个人月历矩阵 & 时间轴轨道**：暗黑精密网格月历（`color-scheme: dark` 原生时间选择器适配），截止时间轴带左侧发光状态轨道与彩色雷达节点。
