请对以下 Binance USD-M 永续合约候选入场信号执行独立证伪审查，并返回严格 JSON 结果：

- 交易对与周期：{{ pair }}（{{ timeframe }}）
- 策略候选方向：{{ candidate_side }}
- 最新收盘价：{{ close }}
- 动量与趋势强度：RSI={{ rsi }}，ADX={{ adx }}
- 波动率：ATR%={{ atr_pct }}
- 永续拥挤度：资金费率={{ funding_rate }}，持仓量变化%={{ open_interest_change_pct }}
