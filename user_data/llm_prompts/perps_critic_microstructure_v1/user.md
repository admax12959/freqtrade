请审查以下 Binance USD-M 永续合约微观结构快照，判断是否存在基差错位、杠杆拥挤或短周期追单风险，并返回严格 JSON 结果：

- 交易对与周期：{{ pair }}（{{ timeframe }}）
- 策略候选方向：{{ candidate_side }}
- 价格与基差：收盘价={{ close }}，标记价={{ mark_price }}
- 短周期动能：1根涨跌幅(%)={{ price_change_pct_1 }}，4根涨跌幅(%)={{ price_change_pct_4 }}
- 杠杆与拥挤度：资金费率={{ funding_rate }}，持仓量变化%={{ open_interest_change_pct }}
