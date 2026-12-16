请按保守风控标准审核以下 Binance USD-M 永续合约市场快照，并返回严格 JSON 决策：

- 交易对与周期：{{ pair }}（{{ timeframe }}）
- 策略候选方向：{{ candidate_side }}
- 最新收盘价：{{ close }}
- 动量指标：RSI={{ rsi }}
- 波动结构：ATR%={{ atr_pct }}，布林带宽={{ bb_width }}
- 永续拥挤度：资金费率={{ funding_rate }}，持仓量变化%={{ open_interest_change_pct }}
