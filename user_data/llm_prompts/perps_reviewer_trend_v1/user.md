请按趋势跟踪标准审核以下 Binance USD-M 永续合约市场快照，并返回严格 JSON 决策：

- 交易对与周期：{{ pair }}（{{ timeframe }}）
- 策略候选方向：{{ candidate_side }}
- 最新收盘价：{{ close }}
- 均线结构：EMA快线={{ ema_fast }}，EMA慢线={{ ema_slow }}
- 动量与趋势强度：RSI={{ rsi }}，ADX={{ adx }}
- 波动与资金费率：ATR%={{ atr_pct }}，资金费率={{ funding_rate }}
