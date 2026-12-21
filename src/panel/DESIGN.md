# OCS 小管家 · 面板设计规范

> 适用范围：`答题系统\panel\` 下四个页面（`console.html` / `show.html` / `show3d.html` / `wrongbook.html`）。
> 本文是改 UI 的唯一口径。数值全部来自本工程实测，不使用外部设计系统的值。
> 上位原则：**每个像素都要有动机。** 一个修饰只有能"传达状态变化"或"把注意力引向高优先级动作"时才保留，否则删掉。
> 冲突时的取舍优先级：正确性 > 可用性（可读、可点、不卡）> 一致性 > 视觉惊艳 > 新奇。

---

## 1. 视觉主题与氛围

这是个**本地运行、离线可用**的运维面板，不是营销页。气质取向是"仪表台"：安静、密、可扫读，靠信息层级和留白撑着，不靠光效。

- 四套主题全部保留：`aurora`（极光，深色默认）、`porcelain`（瓷白，浅色）、`magma`（熔岩）、`abyss`（子夜，旧 `midnight` 的迁移别名）。
- 背景是**单一平色** + 最多一处不超过 12% 不透明度的方向光（`radial-gradient(900px 360px at 18% 0%, var(--raw-light), transparent 70%)`）。工作区必须干净。
- 强调色只有一个：每个主题一个 `accent`（`aurora` `#3ca2dd` / `porcelain` `#186c91` / `magma` `#e96e3a` / `abyss` `#7b93b8`）。**不做大面积渐变场、不做极光光球，壳上不出现第二个强调色。**
- 不用装饰性纹理、不用暗角、不用扫描线。3D 页的 canvas 上不叠任何 CSS 滤镜或 `backdrop-filter`（每帧两次全屏合成，集显会掉到 30 帧以下）。
- 字体一律系统栈：`"Segoe UI","Microsoft YaHei UI","PingFang SC",sans-serif`。不引外部字体、不引 CDN，包要能断网用。
- `porcelain` 不加暖纸感、不换衬线字。浅色就保持中性偏冷的米白（`#f4f4ef`）+ 系统无衬线。

**现状实测（四页合计）**：`border` 16 处、`box-shadow` 4 处、`linear-gradient` 16 处（全部是每页 4 个主题色片，属功能件）、`backdrop-filter` 0、emoji 0、外链 0。

## 2. 色板与语义角色

三层结构，改色只动第一层。

### 2.1 原始层（唯一放色值的地方）

`body[data-theme="<name>"]` 上，四套各一份。

| 原始变量 | aurora | porcelain | magma | abyss |
|---|---|---|---|---|
| `--raw-bg` | `#070a10` | `#f4f4ef` | `#0d0705` | `#08090d` |
| `--raw-surface` | `#0f1520` | `#ffffff` | `#160d09` | `#101319` |
| `--raw-surface-2` | `#151d29` | `#fbfbf7` | `#1e120c` | `#171b23` |
| `--raw-line` | `#1e2834` | `#e3e3da` | `#2a1a12` | `#232833` |
| `--raw-line-2` | `#2b3746` | `#cdcec2` | `#3b251a` | `#333a49` |
| `--raw-text` | `#edf1f7` | `#14161a` | `#f5efea` | `#e9ecf2` |
| `--raw-text-dim` | `#8b96a8` | `#5f6875` | `#a08d82` | `#8b93a3` |
| `--raw-text-faint` | `#7e8692` | `#686e77` | `#8b7d76` | `#828a97` |
| `--raw-accent` | `#3ca2dd` | `#186c91` | `#e96e3a` | `#7b93b8` |
| `--raw-accent-2` | `#7783cf` | `#6d44a7` | `#deb554` | `#9aa8c4` |
| `--raw-ok` | `#66cc90` | `#3caa6a` | `#66cc90` | `#66cc90` |
| `--raw-bad` | `#cc6677` | `#aa3c45` | `#cc6677` | `#cc6677` |
| `--raw-warn` | `#ccaa66` | `#aa813c` | `#ccaa66` | `#ccaa66` |
| `--raw-light` | `rgba(60,162,221,.10)` | `rgba(24,108,145,.07)` | `rgba(233,110,58,.10)` | `rgba(123,147,184,.10)` |

> 配色迁移（2026-12-17）：原 `midnight`（午夜青）已换为 `abyss`（子夜，钢蓝灰 accent `#7b93b8`），旧青绿值作废。别名双保险：CSS 里 `body[data-theme="midnight"]` 只作为与 `abyss` 并列的别名选择器，不复制色值；JS 里四页都有 `THEME_ALIAS`（`midnight → abyss`）与 `normalizeTheme`。读取 `ocs-theme` / `?theme=` 时把 `midnight` 归一为 `abyss` 并回写 localStorage，老值自动改写。3D 主题表 key 同步为 `abyss`；`THEME_3D.abyss.ground` 为 `0x2a3040`（2026-12-17 从 `0x2e3a50` 压暗一档，bloom / pipe 参数不变）。

数据系列（柱状图/环形图/流程色）`--raw-d1`–`--raw-d5`，暗色三主题共用一套、porcelain 一套浅色：
暗色 `#66a2cc #9066cc #cc6699 #cc8b66 #66cc9c`；porcelain `#3c7caa #6a3caa #aa3c73 #aa643c #339977`。
**`d1` 不再等于 `accent`**：需要高亮/选中的系列显式用 `--accent`，不许借 `d1` 顶。图表色板只回答"这是第几条系列"，不承担强调。

### 2.2 语义层（页面只许用这一层）

挂在 **`body`** 上，**不能挂 `:root`** —— 自定义属性里的 `var()` 在声明它的元素上求值，`:root`(html) 拿不到 `body[data-theme]` 上的 `--raw-*`，会导致整页退回白底。

| 语义变量 | 指向 | 用在哪 |
|---|---|---|
| `--bg` | `--raw-bg` | 页面底色 |
| `--surface` | `--raw-surface` | 卡片、面板、弹层 |
| `--surface-2` | `--raw-surface-2` | 卡内次级块、输入框、hover 底 |
| `--line` | `--raw-line` | 分隔线、1px 描边 |
| `--line-strong` | `--raw-line-2` | 强分隔、可点元素描边 |
| `--text` / `--text-dim` / `--text-faint` | 三级文字 | 主文 / 说明 / 辅助 |
| `--accent` | `--raw-accent` | 主按钮、选中态、状态点 / 进度条 / 徽标、图表显式系列。**壳上唯一的强调色**；不再用于大号 KPI 数值 |
| `--accent-2` | `--raw-accent-2` | **只用于图表系列第二条**。禁止出现在按钮、导航、标签、徽标等 UI 壳上 |
| `--accent-soft` | `color-mix(in srgb, var(--accent) 14%, transparent)` | 选中底、hover 底 |
| `--ok` / `--bad` / `--warn` | 语义绿 / 红 / 黄 | 状态点、色块、浅底徽章。语义色只承载含义，不做装饰 |
| `--ok-ink` / `--bad-ink` / `--warn-ink` | `color-mix(in srgb, var(--ok) 72%, var(--text))` | **语义色当文字时用这一层**：暗色三主题自动提亮，实测 5.0–6.5，都过 4.5:1。**porcelain 例外**：它的 ok 绿比主文字浅，混得越多越浅，故在 `body[data-theme="porcelain"]` 内覆盖为 60%（对白卡 6.03 / 对页底 5.47） |

兼容别名（`--panel` `--stroke` `--txt` `--dim` `--a1` `--c1`…`--c5`、3D 页的 `--cy` `--pu` `--txt` `--dim` `--dim2` `--line2`）只用于让历史规则不断色，新代码不许再用。

3D 材质取色（`show3d.html` 的 `THEME_3D`）：**强调色族群只有三个键 `accent` / `accent2` / `ok`**，四主题各一份（`ok` 只给存档段管路，语义是"落盘成功"，不是 UI 语义色复用）。管路一律按族群键取色——**管身与流动点同源同色（同读 `THEME_3D[curTheme][colorKey]`），禁止一处涂色一处留字面量**；新增管路只传键名，不传 hex。

管路的混合模式也按主题走，写在 `THEME_3D[t].pipe` 里（`tubeBlend` / `flowBlend` 及各自 opacity、点大小）：**浅底（porcelain）用 `NormalBlending`，暗底用 `AdditiveBlending`**——加性混合只能提亮，深色管身在浅底上会被推成白色。材质构造处禁止再写死 `blending` / `opacity` / `size`，切主题时由 `applyTheme3D` 同步这些渲染状态（材质不重建）。

地面光池 / 基座环带 / 刻度短线同理，统一写在 `THEME_3D[t].groundGlow`：`colorKey` 只认 `accent`/`accent2`/`ok` 单源取色，`blend` 与 `wideOp`/`bandOp`/`baseOp`/`ringOp`/`tickOp`/`pedestalOp`/`pedestalPulse` 按主题分参（浅底 porcelain 用 `NormalBlending` 且强度压一档，暗色三主题用 `AdditiveBlending`）。强调材质构造时先解析初始主题（`?theme=` → `localStorage` → `aurora`）并按当前主题取色，同时登记到 `ACCENT_MATS`，首帧即正确，不再留 `0x5ee7f2` 一类历史字面量。

### 2.3 状态色规矩

- 状态点必须"色点 + 文字"成对出现（`运行` / `停止`），色盲用户也能读。
- 绿色只表示"在线/正常"，红色只表示"故障/失败"，橙色只表示"进行中/待办"。不拿状态色做装饰。

### 2.4 可读性与状态弱化

- 小字（≤12.5px）对比度硬门槛 **4.5:1**（WCAG 1.4.3）。任何"弱化 / 置灰 / 已完成"的视觉处理都不许把它压到线下。
- **状态弱化不许用 `opacity` 淡文字**，只能"降文字令牌一档 + 降背景 / 边框对比"。`opacity` 是对整棵子树连同它自己的底一起做的混合：文字色和背景色同时往页面底色靠，比值必然被压穿。实例：`wrongbook` 的 `.item.done` 用 `opacity:.55` 时，porcelain 标题 12.5px 掉到 **4.02**、正文 12.5px 掉到 **2.28**，两个都低于 4.5。
- 正确姿势（`.item.done` 现行实现）：底 `--surface` → `--surface-2`，题干与 `.info b` 从 `--text` 落到 `--text-dim`（porcelain 5.44），标签色不动，hover 把底提回 `--surface`。层级靠"面 + 文字令牌"表达，不靠整体透明度。

### 2.5 大面积彩色的边界

2026-12-17 整治后统一执行：

- **大号数值走 `--text`**：`console` 的概览大数 `.kpi-main .v`、`show` 的 `.cell .n`、`show3d` 的 `.stat .n` 以及页标题强调字都不再着 `--accent`，也不使用渐变文字。
- **导航选中态不实心**：`#navx a.on` 四主题统一 `--accent-soft` 底 + `--accent` 字，hover 只加淡底；不允许实心 accent 大色块。
- **`--accent` 只允许出现在**：状态点、选中态（软底 + 文字）、进度条、徽标 / 小 chip、图表显式系列、主行动按钮。禁止用于大面积背景、页面标题、普通正文、卡片正文和未列出的装饰。
- `--accent-2` 仍只用于图表第二系列；`ok/bad/warn` 只按语义用于状态点、色块和浅底徽章，不做装饰。

## 3. 字体层级

单一字体族，靠字号、字重、颜色拉开层级。数字一律 `font-variant-numeric: tabular-nums`，防止刷新时跳动。

| 角色 | 字号 / 字重 | 说明 |
|---|---|---|
| 展示大数字 display | 52px / 400，`letter-spacing:-.025em` | 仅 `console` 概览左大数、`show` 首屏 `h1` 两处；窄屏降到 32 |
| 展示数字 display | 32px / 400 | `show` 的 `.cell .n` |
| 页级标题 | 22px / 500 | 各页标题 |
| 区块 / zone 标题 | 18px / 500 | `h2`、`.dname` 一类 |
| 副标 / 引导文 | 15px / 400–500 | `.lede`、大数后缀 |
| 正文 | 13.5px / 400，行高 1.6–1.95 | body 基准 13.5，卡片正文默认值 |
| 表格 / 紧凑控件 | 12.5px / 400 | 表格单元、按钮、输入框 |
| chip / 来源标签 | 11.5px / 400 | 分段控件、来源角标 |
| 表头 / 微型标签 / 注释 | 10.5px / 400 | 轴标、表头、注脚 |

只有这 9 档（7 档 UI + 2 档 display），四页共用。旧散值按此映射收口，不允许再出现中间值：9–10.5→10.5、11–11.5→11.5、12–12.5→12.5、13–14.5→13.5、15–17→15、19–20→18、22–26→22、32–40→32、44–56→52。

规则：

- 字重只用 400 / 500，600 是上限（仅 `.on` 激活与卡片标题）；靠字号和颜色拉层级，不靠加粗。所有数字 `font-variant-numeric: tabular-nums`。
- 改字号后行高溢出，只在 4px 节奏内调 `line-height`，**不新造字号**。
- 不写全大写 + 大字距的等宽小标签（`01 — OVERVIEW // ACTIVE`、`RELAY SANDBOX`、`LOCAL ANSWER RELAY` 这类），这类一律删除或改成正常中文小标题。
- 标题和按钮前不加 emoji。
- 渐变文字（`background-clip:text`）已全部删除；强调按 §2.5 的边界使用 `--accent`，大号数值走 `--text`。

## 4. 组件状态

| 组件 | 常态 | hover | active / 选中 | 禁用 / 无数据 |
|---|---|---|---|---|
| 主按钮 `.btn-primary` | 底 `--accent`，字 `#04121a` | 亮度降 6% | `translateY(1px)` | `opacity:.45` + `cursor:not-allowed` |
| 次级按钮 `.btn` | 透明底 + `1px --line-strong` | 底 `--surface-2`，字转 `--text` | 底 `--accent-soft`，字 `--accent` | 同上 |
| 可点行 `.row` | 无底 | `background:var(--surface-2)`，150ms，**不位移** | 左侧 3px `--accent` 竖条 | — |
| 卡片 / 区块 | 底 `--surface`，圆角 `--r-lg`，无描边 | 无（非交互不加） | 选中时 `--e1` | 内容位显示 `—`，不显示 0 冒充数据 |
| 分段控件 `.chip` | `--surface-2`，字 `--text-dim` | 字转 `--text` | `--accent` 底 + 深色字（`porcelain` 用白字） | — |
| 弹层 `.sheet` | `0.95 → 1`，`--d-med` `--ease` | — | — | `Esc` 关闭，点遮罩关闭 |
| 状态点 `.dot` | 8px 圆 + 文字 | — | — | — |
| 输入框 | 底 `--surface-2`，无描边 | 描边 `--line-strong` | `:focus-visible` 外环 `0 0 0 2px var(--accent-soft)` | — |

动效可用清单（按页面分配，**不是每页都加**）：

| 页面 | 允许的动效 |
|---|---|
| `show` | 滚动叙事联动（左列表切换 + 右 SVG 管线点亮）、分区块进场（`opacity` + `translateY(8px)`，间隔 40ms）、KPI 数字滚动（600ms，仅首次）、一层视差（背景慢于前景，封顶 60px） |
| `console` | KPI 数字滚动（仅首次）、分区进场（8px + 40ms）、可点行 hover 只换底色（不位移）、弹窗 `0.95→1`（`--d-med`） |
| `show3d` | 选中节点边缘流光（走一圈 1.2s，仅选中时）、相机缓动、连线光点表示流向 |
| `wrongbook` | 列表项错峰进场（`translateY(6px)` + `opacity`，间隔 40ms 封顶 240ms）、展开答案高度过渡（`grid-template-rows` `0fr↔1fr`，`--d-med`） |

硬参数：

- **缓动只有一条**：`--ease:cubic-bezier(.2,.7,.2,1)`，四页所有 `transition`/`animation` 都走它，不允许再出现 `ease` / `ease-out` / 自写 `cubic-bezier`。
- **时长只有三档**：`--d-fast:.12s`（颜色、描边、opacity 等轻反馈）/ `--d-med:.2s`（控件、卡片、折叠）/ `--d-slow:.35s`（进场、进度、大块淡入）。
- **禁止过渡布局属性**：不写 `transition:width/height`。进度条、竖线这类改固定轨道 + `transform:scaleX/scaleY`（必须带 `transform-origin`），只过渡 `transform`。
- **hover 不用位移**：`translateY(-2px)` 一律去掉，悬停只改颜色 / 表面；`transform` 只留给进场与图形本身。
- **动画终态不许写死常量**：`@keyframes` 的 `to` 里不许写死 `opacity` / `transform` 的字面值，必须读变量（如 `opacity:var(--item-end-op,1)`）。`animation-fill-mode:both` 会让最后一帧常驻，而动画来源在层叠中高于普通声明——写死 `to{opacity:1}` 会永久压住 `.item.done{opacity:.55}` 这类状态样式，表现为"状态样式压根没生效"。实例：`wrongbook` 的 `.item.done` 曾因 `itemIn` 的 `to{opacity:1}` 整条失效（2026-12-11 连修两次），现在终态是 `var(--item-end-op,1)`。
- `linear` 只允许出现在 `show3d` 的载入旋转图标；3D 相机的 JS 缓动不属界面动效，不受此约束。

3D 后处理（Bloom）：

- 参数按主题走，写在 `THEME_3D[t].bloom` 里，由 `applyTheme3D()` 赋给 `bloomPass` 的三个公开属性。**不重建 composer、不 toggle `enabled`**（关了再开会丢 renderTarget）。
- 暗色三主题 `strength .62 / radius .55 / threshold .82`；porcelain `strength .35 / radius .40 / threshold 1.35`。
- **浅色主题的 Bloom 阈值必须 ≥1.3**：porcelain 雾底 `#e6e6df` 经 `toneMappingExposure 1.22` + ACES 后亮度约 **0.796**，而 UnrealBloomPass 的软膝盖是 `threshold×0.5`，`threshold .82` 的渐变区间是 `0.41~1.23`——雾底正好落在区间中段（smoothstep≈0.46），整块雾面吃到 46% 泛光，表现为平台发白、机器边缘晕开、网格消失。抬到 1.35 后区间 `0.675~2.025`，雾底只吃约 2%，发光件（≈1.0）仍有约 15% 光晕。改雾色/曝光后必须重算这条。

## 5. 间距与栅格

- 8pt 网格，只有六档：`--s1:8` `--s2:16` `--s3:24` `--s4:32` `--s5:40` `--s6:64`。不再出现 14px / 18px / 22px 这类散值。
- 圆角只有三档令牌：`--r-sm:8`（小件、标签、按钮）/ `--r:12`（中间态）/ `--r-lg:16`（卡片、面板），另有 `--r-pill:99px` 只给 chip 与导航激活态。散值只允许 `4px`（内层标签）与 `50%`（圆点/头像）；原 2/3/5px 已统一为 4px。
- 嵌套关系按「内圆角 = 外圆角 − 内边距，最小 4px」：`--r-lg` 卡片（内边距 8–16）里放 `--r-sm` 或 4px 的标签；不允许外圆内方的错位。
- 主工作区**非对称**，不做等宽平铺：`console` 用 `1.35fr 1fr`（概览）、`1.55fr 1fr`（图表、运行）；`show` 用 `1.45fr .55fr`（叙事）、`1.25fr 1fr`（厂商）。
- 区块之间只用一条 `1px var(--line)` 分隔（`.zone + .zone{border-top}`），**不再给每块都套 border + shadow**。区内靠留白、分隔线、字重分层。
- 页面外边距：`console` 32px、`show` 40px、`wrongbook` 40px（窄屏降到 16px）。`show3d` 是满屏三栏，无外边距。

## 6. 阴影与层级

| 层级 | 变量 | 值 | 用在哪 |
|---|---|---|---|
| 0 | `--e0` | `none` | 默认。绝大多数容器**就该没有阴影** |
| 1 | `--e1` | `0 0 0 1px var(--line), 0 1px 2px rgba(0,0,0,.24)` | 需要离开页面一点的卡（首要 KPI、需要强调的单块） |
| 2 | `--e2` | `0 0 0 1px var(--line-strong), var(--raw-shadow-lg)` | 浮层：弹窗、抽屉 |

`box-shadow` 现状：`console` 3 处、`show` 1 处、`show3d` 0 处、`wrongbook` 0 处，合计 4 处（改前 12 处）。新增容器**默认 `--e0`**，需要才升一档，不许叠两层阴影。

## 7. Do 与 Don't

**Do**

- 每个修饰先问"它传达了什么状态变化"；答不出来就删。
- 用留白和分隔线分区，而不是给每块加描边。
- 状态一定"颜色 + 文字"成对。
- 数字用 `tabular-nums`，缺数据显示 `—`。
- 断网可用：图标用内联 SVG，字体用系统栈，库只用 `lib/` 里的本地文件。
- 改完一页立刻起服务确认 200 + 截图看一眼再改下一页。

**Don't**（来自《LLM UI Smells》，本工程已清零的项不许回潮）

1. 等宽/大字距小标签当"眉毛"（`01 — OVERVIEW // ACTIVE`）。
2. 把实现细节写给用户看（"基于 xxx 架构"、"纯前端处理"、"全部几何体由代码程序化生成"）。
3. 假装在跳的徽章：常态却做呼吸灯的绿点、无意义的 `VERIFIED`。
4. 紫色渐变 + 极光光球单一文化（背景大面积渐变场已删除，青紫只做强调色）。
5. 卡片套卡片、卡片里再套网格。
6. 标题和按钮前挂 emoji。
7. 营销腔：赋能 / 解锁 / 一站式 / 极速 / 丝滑 / 强大 / 全新体验 / 焕新。
8. 二阶 AI 味：为了躲紫色，集体改成米黄纸底 + 衬线字 + 陶土色 + 标题前双斜杠。
9. 常驻呼吸光、与场景无关的扫描线、随机漂移粒子、页面一打开就在转的光。
10. 用 CSS 滤镜或 `backdrop-filter` 盖在 3D canvas 上（要用就走 WebGL 内部改材质）。
11. 引入任何外部 CDN（字体、图标、JS）。
12. 为一个效果重写整个大文件 —— 51KB / 70KB 的页面用定向修改。

### 7.1 已知不做（是决定，不是遗漏）

| 项 | 为什么不做 |
|---|---|
| 面板静态分发上 HTTP keep-alive | 一按 F5 只建 7~10 条回环连接，把 `request_queue_size` 从 5 提到 128 后失败率已从 0.69% 归零（3120 次 0 失败）。上 keep-alive 要动 `Connection` 头与超时回收，故障表现会从"报错"退化成"偶发卡住"，风险大于收益。回归脚本 `测试\_panel_static_probe.py` 留着守门。 |
| macOS Gatekeeper 首次放行、Finder 双击交互、用户机器 python 环境 | 手上没有真 Mac，只在 macOS runner 上验了"服务能起 + 脚本语法与权限"。这三项写进 README 验证矩阵的"未在真机验证"行，不许在文档里写成"已验证"。 |
| `answer_memory.db` 收进发布包 | 运行期数据文件，两个 zip 都不含它（已核对 namelist），不随包分发，无需处理。 |

## 8. 响应式断点

| 断点 | 命中后 |
|---|---|
| `> 1100px` | 完整三栏（`show3d`）/ 非对称双列（`console` `/ `show`） |
| `≤ 1100px` | `console` 图表与运行区转单列；`show3d` 收掉左右侧栏只留 canvas |
| `≤ 1000px` | `show` 叙事区转单列并隐藏 SVG 管线，KPI 2 列，三卡与厂商区转单列 |
| `≤ 720px` | 外边距降到 16px，KPI 单列，`show` 的区块标题与提示改上下排，`console` 隐藏搜索框、弹层 KV 单列 |

验收宽度固定三档：**1440 / 1024 / 390**。390 下不许出现横向滚动条，不许文字压字。

## 9. 给 Agent 的速查提示词

改这个面板的 UI 时，把下面这段直接当约束用：

```
你在改 OCS 小管家 8770 面板（答题系统\panel\ 下 console/show/show3d/wrongbook 四个 HTML）。
先读 答题系统\panel\DESIGN.md，它是唯一口径。

硬约束：
- 令牌三层：原始层 body[data-theme] 只放 --raw-*，语义层和层级层必须挂 body，不能挂 :root。
- 颜色只用语义变量（--bg --surface --surface-2 --line --text --text-dim --accent…），不写裸色值。
- 新容器默认 --e0；圆角只用 --r-sm/--r/--r-lg（内层标签 4px）；间距只用 --s1..--s6。
- 字号只用 9 档（10.5/11.5/12.5/13.5/15/18/22 + display 32/52），字重 400/500、600 封顶。
- 图区之间用 1px --line 分隔，不给每块加 border + shadow。
- 动效按页分配（见 DESIGN.md 第 4 节），不在清单里的不加；只动 transform/opacity；缓动只有 --ease，时长只有 --d-fast/--d-med/--d-slow。
- 全局保留 @media (prefers-reduced-motion: reduce) 降级。
- 不引外部 CDN、不加 emoji、不写营销词、不把实现细节写进界面。
- 不改端口 / API 路径 / /status 返回结构；前端只读现有字段。
- 大文件用定向修改，改完立刻起 8770 确认 200 并截图。

判据：每个像素都要有动机。答不出"它传达了什么状态"的修饰，删掉。
```

---

## 附：本文件对应的实测基线（2026-12-11）

| 文件 | 字节 | border | box-shadow | linear-gradient | radial-gradient | backdrop-filter | @keyframes | reduced-motion |
|---|---|---|---|---|---|---|---|---|
| console.html | 61,951 | 5 | 3 | 4 | 1 | 0 | 2 | 1 |
| show.html | 26,046 | 2 | 1 | 4 | 1 | 0 | 0 | 1 |
| show3d.html | 78,056 | 6 | 0 | 4 | 0 | 0 | 1 | 2 |
| wrongbook.html | 14,871 | 3 | 0 | 4 | 0 | 0 | 1 | 1 |

`border-radius` 计数 54 处：令牌 30（`--r-sm` 15 / `--r-lg` 13 / `--r-pill` 1 / `--r` 1）+ 内层 4px 13 处 + `50%` 圆点 11 处，2/3/5px 散值 0。
字号实渲染只剩 9 档（7 UI + 2 display），字重只剩 400/500/600；transition 全部走 `--ease` + 三档时长，layout 属性过渡 0。
`class="card"` 由 19 降到 0（`console`），改为 4 个 `.zone` 功能区。
外链 0，emoji 0，`backdrop-filter` 0。

~~已知待收敛项：字号仍存在 18 档散值（目标 7 档），另行处理；porcelain 的 `d5`（`#3caa76`）对白卡只有 2.94:1…~~
**已解决（2026-12-11 排版收口）**：字号已收成上述 9 档；porcelain `--raw-d5` 由 `#3caa76` 改为 **`#339977`**（对白卡 3.52:1、对页底 `#f4f4ef` 3.19:1，均过 WCAG 1.4.11 的 3:1，色相保持青绿）；圆角 2/3/5px 归入 4px、99px 只留 chip 与导航激活；动效缓动收成一条 `--ease`、时长三档。统计卡装饰性小图经全站 grep（`sparkline`/`mini-bar`）确认为 0，该项无需改动。

发光材质（AdditiveBlending）共 21 处（统计日期 2026-12-21）：暗色主题表 9 处（aurora / magma / abyss 各 groundGlow.blend + tube + flow 的 blend 参数）+ 非管路 12 处（halo / haloHot、三精灵、lens、shell / inner / coreHot2、点火 beam / beamCore、selRing）。地面光池 / band / 基座环 / tick 不再写字面量，管路构造一律取 `p.pipe.*Blend`，地面光一律取 `p.groundGlow.blend`。2026-12-10 历史口径为 21 处，12-15 含地面光字面量时为 24 处，本轮收口后回到 21 处。
