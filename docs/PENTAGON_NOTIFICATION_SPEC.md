# 五角大楼 BLUF 决策简报与低延迟人工审批推送规范

本文档为 Freqtrade 实盘人工审批总闸 (Human-in-the-Loop Manual Approval Gate) 与多通道通知推送的权威工程规范。所有策略、REST 接口、Telegram 与 Discord 渲染器均须严格遵守本规范。

---

## 1. 五角大楼 BLUF 决策简报信息流规范

### 1.1 零自动下单硬约束 (Fail-Closed)
- 当配置项 `manual_approval_required: true` 时, 系统对所有自动建仓与自动信号平仓 (`exit_signal`, `roi`, `custom_exit`, `llm_risk_exit`) 默认执行失败关闭 (Fail-Closed), 严禁自动下单。
- 仅以下三类情形允许成交:
  1. 携带由 `SignalApprovalManager` 签发且未被核销的单次人工审批令牌 (`approved:<SIG-ID>` / `approved_exit:<SIG-ID>`);
  2. 操作员显式下达的人工强制指令 (`force_entry` / `force_exit`);
  3. 交易所级硬止损与强平保护 (`stop_loss`, `stoploss_on_exchange`, `trailing_stop_loss`, `emergency_exit`, `liquidation`), 确保闪崩防护永不失效。

### 1.2 全中文五段式固定结构与零 Emoji 红线
- 除真实技术专有名词 (`BTC/USDT:USDT`, `ETH/USDT:USDT`, `BNB/USDT:USDT`, `USDT`, `EMA`, `RSI`, `ADX`, `ATR`, `STOP_MARKET`, `Qwen`, `TTL`, `Trace ID`, `BLUF`) 外, 所有标题、段落名、状态词、页脚及字段标签均使用简洁中文。
- **严格零 Emoji 红线**: 任何决策简报、执行回报、告警通报、测试消息及按钮文案不得包含任何 Unicode Emoji、象形符号、变体选择符 (`U+FE0F`) 或零宽连接符 (`U+200D`)。协议层通过 `strip_emojis()` 强制清洗, 自动化测试通过 `contains_emoji() == False` 执行 CI 门禁。

#### 决策简报标题与五段骨架
- **标题格式**: `[决策简报 // SIG-XXXX] BTC/USDT:USDT — 拟议做多` (或 `拟议做空` / `拟议平仓`)
- **五段结构**:
  1. `一、核心结论 (BLUF)`: 1 至 2 句直给方向、参考价、建议杠杆、硬止损边界与核心提醒。
  2. `二、盘面态势与账户敞口`: 交易对、周期、策略指标快照、可用保证金与当前持仓数。
  3. `三、模型研判依据`: Qwen 置信度 (对照门槛)、风险系数、Trace ID 与事实性研判要点。
  4. `四、四档仓位测算与硬风控`: `全仓 (100%)` / `3/4仓 (75%)` / `半仓 (50%)` / `1/4仓 (25%)` 的保证金 (`USDT`)、名义价值 (`USDT`) 与最小下单额校验状态, 以及 `STOP_MARKET` 硬止损价与参考止盈价。
  5. `五、请下达决策指令`: 对应通道的批准与驳回操作入口及 TTL 自动作废说明。

- **标准运行事件与告警通报**: 采用统一中文结构 `一、核心结论 (BLUF)` / `二、关键数据` / `三、后续动作`, 同样遵守零 Emoji 红线。

---

## 2. Telegram 专属排版与交互规范

由协议层 `render_telegram_brief(signal_or_brief)` 统一生成:

- **原生 HTML 标签**: 仅使用 `<b>`、`<code>`、`<pre>`、`<blockquote expandable>`, 所有动态文本经 `html.escape()` 转义, 彻底杜绝下划线 (`ta_ema_momentum_long`, `STOP_MARKET`) 或尖括号 (`EMA9 > EMA21`) 导致的 Markdown 解析失败。
- **手机竖屏防折行**: 关键指标与四档仓位表封装于紧凑 `<pre>` 等宽块中 (行宽控制在 38 列以内), 避免移动端换行错位。
- **折叠详情区**: 完整技术指标、账户敞口、模型研判与风控说明置于 `<blockquote expandable>` 中, 首屏 3 秒即可完成核心决策。
- **长度硬护栏**: 渲染结果强制限制在 `4000` 字符以内 (留出 Telegram `4096` 上限安全余量), 绝不截断 HTML 标签。
- **两行内联键盘 (零 Emoji)**:
  - 建仓简报:
    - 第一行: `[全仓 100%]` (`approve_sig__<ID>__100`) | `[3/4仓 75%]` (`approve_sig__<ID>__75`) | `[半仓 50%]` (`approve_sig__<ID>__50`) | `[1/4仓 25%]` (`approve_sig__<ID>__25`)
    - 第二行: `[驳回放弃]` (`reject_sig__<ID>`)
  - 平仓简报:
    - 第一行: `[批准平仓]` (`approve_sig__<ID>__100`) | `[驳回保留]` (`reject_sig__<ID>`)
- **命令语法与即时响应**:
  - `/pending`: 列出所有未过期的待审批简报及按钮。
  - `/approve SIG-XXXX [100%|75%|50%|25%|all|3/4|4/3|1/2|1/4|<USDT金额>] [杠杆倍数]`: 支持全部常见档位别名 (`4/3` 兼容为 `3/4` = 75%) 及自定义保证金。
  - `/reject SIG-XXXX [原因说明]`: 立即作废信号并广播确认。
  - 点击内联按钮后, 系统**先**执行 `await query.answer("已收到指令, 正在校验并执行...")` 提供 100ms 内即时反馈, 再异步执行交易所委托。

---

## 3. Discord 专属排版规范 (Embed 2.0)

由协议层 `render_discord_brief_embed(signal_or_brief)` 与 `format_discord_pentagon_event_embed(...)` 统一生成:

- **语义左侧色条**:
  - 拟议做多 / 建仓 / 盈利平仓: `0x1B7F4B` (军绿)
  - 拟议做空 / 亏损平仓: `0xB83232` (深红)
  - 拟议平仓审批: `0xC78D1E` (琥珀)
  - 风控告警 / 异常 / 强平预警: `0xD92D20` (警戒红)
  - 系统状态 / 连通性测试 / 常规信息: `0x1D4E89` (海军蓝)
- **卡片信息层级**:
  - `author.name`: `决策简报 | 实盘人工审批 | <交易对>` (标准事件为 `实盘运行简报` / `风控告警简报`)
  - `title`: `[决策简报 // SIG-XXXX] <交易对> — 拟议做多`
  - `description`: `**一、核心结论 (BLUF)**` + 精炼决策结论
  - 3 列 `inline: true` 态势矩阵: `现价 / 周期`、`杠杆 / 硬止损`、`Qwen 置信度 / Trace ID`
  - 非内联结构段: `二、盘面态势与账户敞口`、`三、模型研判依据`、`四、四档仓位测算与硬风控` (代码块对齐表)、`五、请下达决策指令`
  - `footer.text`: `TTL 300s | 禁止自动下单, 超时自动作废`
  - `timestamp`: ISO-8601 UTC 时间戳 (由 Discord 客户端按本地时区原生渲染)
- **主/告警分频道路由**: `WARNING`, `EXCEPTION`, `PROTECTION_TRIGGER`, `PROTECTION_TRIGGER_GLOBAL`, `LIQUIDATION_WARNING` 自动路由至 `alert_channel_id` / `alert_webhook_url`; 决策简报与常规回报发往主频道。
- **平台限长护栏**: 单字段严格钳制在 `<= 1024` 字符, 整张 Embed 严格钳制在 `<= 5800` 字符以内。

---

## 4. 四档仓位计算与最小名义价值护栏

### 4.1 计算公式
- 安全缓冲系数: `safety_ratio = min(0.95, config.tradable_balance_ratio)` (默认 `0.95`), 预留 5% 手续费与维持保证金缓冲, 避免选择 `全仓 (100%)` 时触发交易所 `Margin is insufficient`。
- 四档保证金与名义价值:
  - `stake_amount = round(free_margin * safety_ratio * fraction, 2)` (`fraction` 取 `1.0 / 0.75 / 0.5 / 0.25`)
  - `notional = round(stake_amount * leverage, 2)`
- 批准接口 `POST /api/v1/approvals/{signal_id}/approve` 接收 `{ position_fraction?, stake_amount?, leverage?, note? }`, 并在执行瞬间优先拉取实时可用保证金重新核算。

### 4.2 低于最小名义价值保单机制
- 执行前读取目标交易对在交易所的 `limits.cost.min` (如 `BTC/USDT:USDT` 50 USDT、`ETH/USDT:USDT` 20 USDT、`BNB/USDT:USDT` 5 USDT)。
- 若所选档位对应的 `notional < min_cost`, 系统**拒绝下单且不销毁该待审批信号**, 信号状态保持 `pending`, 并向 Telegram / Web UI 返回明确提示, 操作员可立即改选更大仓位档位或输入自定义金额, 不会丢失当前简报。

---

## 5. 低延迟推送 SLA 与架构保证

| 工程机制 | 实现位置 | 目标 SLA / 效果 |
| --- | --- | --- |
| 持久化 Keep-Alive 连接池 | `freqtrade/rpc/discord.py` (`requests.Session` + `HTTPAdapter(4, 8)`) | 复用 TLS 会话, 消除每次推送的 TCP/TLS 握手开销; `cleanup()` 优雅关闭 |
| 快速建连超时与 429 退避 | `timeout=(min(3.0, t), t)` + `Retry-After <= 2.0s` | 死连接 3s 内快速失败; 限流按服务端响应精准退避 |
| 优先级队列插队 | `freqtrade/rpc/rpc_manager.py` (`PriorityQueue`) | `P0 (0)`: 审批简报/强平/熔断/异常; `P1 (1)`: 成交/警告; `P2 (2)`: 常规状态 |
| 双通道独立并行线程 | `FTRPC-discord` / `FTRPC-telegram` | 任一通道抖动绝不阻塞另一通道或策略主循环 |
| O(1) 缓存解耦 | `DataProvider` + `SignalApprovalManager` | 策略评估零网络 I/O, 推送全异步落盘 |
| 延迟可观测打点 | Discord 推送日志 `latency_ms` | 每次推送记录毫秒级端到端耗时 |

---

## 6. 策略无关标准协议与新策略接入指南

协议定义在 `freqtrade/rpc/brief_protocol.py` (并由 `freqtrade/rpc/approval.py` 统一重导出)。任何新策略 (网格、资金费率套利、趋势突破、ML/LLM 策略) 只需构造标准数据结构, 无需编写任何 Telegram HTML 或 Discord Embed 代码:

### 6.1 核心数据契约
- `BriefMetric(label: str, value: str, group: Literal["market", "indicator", "account"] = "indicator")`
- `DecisionBriefPayload`:
  - 固定骨架: `strategy_name`, `signal_id`, `kind`, `pair`, `side`, `timeframe`, `ref_price`, `leverage`, `stoploss_price`, `take_profit_price`, `bluf`, `ttl_secs`, `expires_at`, `sizing_options`
  - 可插拔策略段: `situation_metrics: list[BriefMetric]`, `assessment_points: list[str]`, `risk_warnings: list[str]`
- 统一渲染入口:
  - `render_telegram_brief(signal_or_brief) -> tuple[str, list[list[tuple[str, str]]]]`
  - `render_discord_brief_embed(signal_or_brief) -> dict[str, Any]`
  - `render_plain_brief(signal_or_brief) -> str`

### 6.2 新策略接入示例 (Python)

```python
from freqtrade.rpc.approval import BriefMetric, build_decision_brief

def submit_funding_arb_entry(self, pair: str, rate: float, funding_rate: float) -> bool:
    mgr = self.dp.get_approval_manager()
    if mgr is None:
        return False  # 失败关闭: 无审批管理器时严禁自动下单

    brief = build_decision_brief(
        strategy_name=type(self).__name__,
        signal_id="PENDING",  # submit_brief 时由管理器自动分配唯一 SIG-XXXX
        kind="entry",
        pair=pair,
        side="short",
        timeframe=self.timeframe,
        ref_price=rate,
        leverage=2.0,
        available_margin=self.wallets.get_free("USDT"),
        stoploss_price=round(rate * 1.02, 4),
        take_profit_price=round(rate * 0.985, 4),
        situation_metrics=[
            BriefMetric("资金费率(8h)", f"{funding_rate:.4%}", group="market"),
            BriefMetric("基差偏离", "+0.18%", group="indicator"),
            BriefMetric("可用保证金", f"{self.wallets.get_free('USDT'):.2f} USDT", group="account"),
        ],
        assessment_points=["永续合约正资金费率处于历史 95 分位, 具备做空收息优势。"],
        risk_warnings=["最大杠杆 2.0x", "硬止损 STOP_MARKET +2.0%"],
    )
    mgr.submit_brief(brief, min_notional=20.0)
    return False
```
