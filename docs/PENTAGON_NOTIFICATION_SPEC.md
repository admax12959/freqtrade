# 交易决策简报与多通道推送规范

## 1. 设计原则（信息论与交易决策视角）

本规范定义 Freqtrade 实盘人工审批决策简报及多通道推送（Discord、Telegram、Web 控制台）的统一契约，严格遵循以下原则：

1. **最大信噪比（SNR）**：卡片中的每个字段必须降低交易员的决策不确定性；严禁推送任何内部规范名称、模板术语或重复数字。
2. **完整本地时间戳**：所有时间展示统一采用本地完整 `YYYY-MM-DD HH:MM:SS` 格式（如 `2026-12-16 03:15:09`），精确到秒。
3. **止损与后退策略一等公民**：任何建仓或平仓信号必须给出明确止损价（含涨跌距离 % 与保证金亏损 %）、1R 保本触发价、目标止盈与盈亏比 `R:R`、盘面结构失效提前撤退条件，以及超时/反转撤退规则。
4. **跨端无错乱排版**：Discord 与 Telegram 均采用原生内联代码与分组卡片布局，避免在移动端折行错乱的宽字符 ASCII 表格；纯文本日志采用 `wcwidth` 东亚字符宽度对齐。
5. **本端闭环交互执行**：Discord (`bot_app` 模式) 与 Telegram 均在消息卡片下方提供原生交互按钮（四档仓位 + 驳回放弃），交易员在任一端均可直接点按执行，无需跨平台跳转。

---

## 2. 策略无关统一数据契约

任何策略（趋势、网格、资金费率套利、ML、LLM）均可直接构造 `DecisionBriefPayload`、`BriefMetric` 与 `RetreatPlan` 并交由 `SignalApprovalManager` 统一渲染与分发：

- `DecisionBriefPayload` (`freqtrade/rpc/brief_protocol.py`)：策略名、信号编号、交易对、方向、周期、参考价、杠杆、止损价、止盈价、四档仓位明细、盘面指标列表、`RetreatPlan`、创建时间与过期时间。
- `BriefMetric(label, value, group)`：可插拔指标条目（`market` / `indicator` / `account`）。
- `RetreatPlan`：
  - `hard_stop`：交易所原生 `STOP_MARKET` 硬止损底线
  - `invalidation_exit`：盘面指标结构破坏时的提前撤退条件
  - `profit_protection`：浮盈 1R 移动保本与目标位分批止盈策略
  - `time_and_fallback`：信号过期时间与持仓超时/反转撤退规则
  - 量化衍生字段：`stop_distance_pct`、`tp_distance_pct`、`max_margin_loss_pct`、`breakeven_price`、`risk_reward_ratio`。

---

## 3. 四档仓位与单笔最大亏损测算

基于实时可开仓保证金（取 `free * 0.95` 与 `available_stake_amount` 的较小值）与统一最小可执行额（综合 `limits.cost.min`、`limits.amount.min * price`、合约步长精度及 Freqtrade 预留缓冲）实时测算四档：

| 档位 | 比例 | 指令别名 | 输出字段 |
| :--- | :--- | :--- | :--- |
| 全仓 100% | `1.00` | `100%`, `all`, `全仓` | 保证金 USDT、名义仓位 USDT、触及止损最大亏 USDT、最小额校验状态 |
| 3/4 仓 | `0.75` | `75%`, `3/4`, `4/3` | 同上 |
| 半仓 50% | `0.50` | `50%`, `1/2`, `半仓` | 同上 |
| 1/4 仓 | `0.25` | `25%`, `1/4` | 同上 |
| 最小可下 | 动态下限 | `min`, `最小`, `最小可下` | 当存在低于最小额的档位且余额可覆盖最小额时自动提供 |

若存在低于最小可执行额的档位，Discord 会禁用对应档位按钮、Telegram 会隐藏不可执行档位、Web 控制台会禁用不可执行档位及批准按钮，并在账户余量允许时提供显式标明金额的「最小可下」一键按钮（严禁静默放大固定比例仓位）。若仍收到低于最小额的程序化或历史请求，系统会拒绝下单并保留该信号为 `pending` 状态，同时返回精确的最小可执行保证金与名义价值。

---

## 4. 平台原生规范

### 4.1 Discord (`bot_app` REST v10 + Gateway v10)
- **左侧色条**：做多翠绿 (`#16A34A`)、做空深红 (`#DC2626`)、平仓琥珀 (`#D97706`)、告警红 (`#EF4444`)、系统蓝 (`#2563EB`)。
- **核心结构**：标题（方向+交易对+周期）→ 核心逻辑与指标行 → 3 列内联价格/止损止盈/盈亏比与置信度 → 止损与后退策略 → 四档仓位与最大亏损 → 页脚（信号编号 + 策略 + 发出时间 + 有效至时间）。
- **原生交互按钮 (`components`)**：
  - 第 1 行（建仓）：`做空/做多 全仓 100%`、`3/4 仓`、`半仓 50%`、`1/4 仓`（做空红色 Danger，做多绿色 Success）。
  - 第 2 行：`驳回放弃`、`刷新报价与余量`。
  - 平仓信号：`确认平仓`、`保留持仓`。
- **交互回调安全**：通过轻量级 `aiohttp` Gateway v10 (`intents=1` GUILDS) 监听 `INTERACTION_CREATE`，严格校验 `channel_id` 与 `owner_id`（缺省 `owner_id` 故障闭锁拒绝执行），3 秒内返回 `type=6` 延迟确认并在完成后更新原卡片与禁用按钮。

### 4.2 Telegram (HTML + 移动端 2×2 按钮)
- 顶部完整本地 `YYYY-MM-DD HH:MM:SS` 时间戳与信号编号。
- 价格与风控、止损与后退策略、四档仓位默认完整可见；盘面明细与模型研判折叠在 `<blockquote expandable>` 中。
- 移动端采用 `2×2 + 1` 内联按钮布局，避免中文按钮文字被截断；点击后即时 `answerCallbackQuery` 响应。

---

## 5. 低延迟推送架构

- `RPCManager` 采用 `PriorityQueue` 实现 `P0`（人工审批简报、强平预警、保护熔断、异常）抢占 `P1`/`P2` 常规状态消息。
- Discord 复用线程安全持久 `requests.Session` Keep-Alive 连接池，配合 `(3s, timeout)` 连接超时与受控 `429 Retry-After` 重试。
- Qwen 推理通过 `LLMManager` 异步执行，策略热路径 `O(1)` 读取缓存，不阻塞推送与心跳。
