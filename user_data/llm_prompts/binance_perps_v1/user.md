请审核以下 Binance USD-M 永续合约市场快照并返回严格 JSON 决策：

- 交易对：{{ pair }}（周期：{{ timeframe }}，K线时间戳：{{ candle_ts }}）
- 价格：收盘={{ close }}，标记价={{ mark_price }}，1/4/12根涨跌幅(%)={{ price_change_pct_1 }} / {{ price_change_pct_4 }} / {{ price_change_pct_12 }}
- 动量与趋势：RSI={{ rsi }}，EMA趋势={{ ema_trend }}（快={{ ema_fast }}，慢={{ ema_slow }}），ADX={{ adx }}
- 波动与永续指标：ATR%={{ atr_pct }}，布林带宽={{ bb_width }}，资金费率={{ funding_rate }}，持仓量变化%={{ open_interest_change_pct }}
- 策略候选信号：{{ candidate_side }}
- 当前持仓状态：方向={{ position_side }}，杠杆={{ position_leverage }}x，未实现盈亏%={{ unrealized_pnl_pct }}
- 近期摘要：{{ recent_candles_summary }}
