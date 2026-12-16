# ruff: noqa: RUF001
"""Simplified Chinese (zh-CN) localization catalog for Freqtrade."""

from __future__ import annotations


ZH_CN_MESSAGES: dict[str, str] = {
    # CLI top-level & groups
    "cli.description": "免费、开源的加密货币量化交易机器人 (Freqtrade)",
    "cli.group.common": "通用参数",
    "cli.group.strategy": "策略参数",
    # CLI subcommands
    "cli.subcmd.trade": "启动交易主程序。",
    "cli.subcmd.create-userdir": "创建 user_data 用户数据目录。",
    "cli.subcmd.new-config": "交互式创建新的配置文件。",
    "cli.subcmd.show-config": "显示解析后的完整配置。",
    "cli.subcmd.new-strategy": "创建新的策略模板文件。",
    "cli.subcmd.download-data": "下载历史回测行情数据。",
    "cli.subcmd.convert-data": "转换 K 线 (OHLCV) 数据格式。",
    "cli.subcmd.convert-trade-data": "转换逐笔成交数据格式。",
    "cli.subcmd.trades-to-ohlcv": "将逐笔成交数据转换为 K 线 (OHLCV) 数据。",
    "cli.subcmd.list-data": "列出本地已下载的行情数据。",
    "cli.subcmd.backtesting": "运行历史回测模块。",
    "cli.subcmd.backtesting-show": "查看历史回测结果。",
    "cli.subcmd.backtesting-analysis": "运行回测入场/出场分析模块。",
    "cli.subcmd.hyperopt": "运行 Hyperopt 参数优化模块。",
    "cli.subcmd.hyperopt-list": "列出 Hyperopt 优化结果。",
    "cli.subcmd.hyperopt-show": "显示 Hyperopt 优化结果详情。",
    "cli.subcmd.list-exchanges": "列出支持的交易所。",
    "cli.subcmd.list-markets": "列出交易所上的市场。",
    "cli.subcmd.list-pairs": "列出交易所上的交易对。",
    "cli.subcmd.list-strategies": "列出可用的策略。",
    "cli.subcmd.list-hyperoptloss": "列出可用的 Hyperopt 损失函数。",
    "cli.subcmd.list-freqaimodels": "列出可用的 FreqAI 模型。",
    "cli.subcmd.list-timeframes": "列出交易所支持的时间周期。",
    "cli.subcmd.show-trades": "显示数据库中的交易记录。",
    "cli.subcmd.test-pairlist": "测试交易对白名单 (Pairlist) 配置。",
    "cli.subcmd.convert-db": "将数据库迁移到其他数据库系统。",
    "cli.subcmd.install-ui": "安装或更新 FreqUI 前端界面。",
    "cli.subcmd.plot-dataframe": "绘制带有技术指标的 K 线图表。",
    "cli.subcmd.plot-profit": "生成收益曲线图表。",
    "cli.subcmd.webserver": "启动 Freqtrade Webserver 与 REST API / Web UI 服务。",
    "cli.subcmd.strategy-updater": "将旧版策略文件升级到当前版本语法。",
    "cli.subcmd.lookahead-analysis": "检测策略中潜在的未来函数 (Lookahead) 偏差。",
    "cli.subcmd.recursive-analysis": "检测策略中潜在的递归指标计算问题。",
    # CLI common / key options
    "cli.opt.verbosity": "详细日志模式 (-vv 输出更多, -vvv 输出全部调试信息)。",
    "cli.opt.logfile": "将日志写入指定文件。特殊值: 'syslog', 'journald'。",
    "cli.opt.version": "显示程序版本号并退出。",
    "cli.opt.version_main": "显示程序版本号并退出。",
    "cli.opt.config": (
        "指定配置文件路径 (默认读取 user_data/config.json 或 config.json)，可多次指定。"
    ),
    "cli.opt.datadir": "历史回测数据根目录路径。查看合约数据时需额外指定 --trading-mode。",
    "cli.opt.user_data_dir": "指定 user_data 目录路径。",
    "cli.opt.reset": "将示例文件重置为初始状态。",
    "cli.opt.recursive_strategy_search": "在策略目录中递归搜索策略文件。",
    "cli.opt.strategy": "指定机器人使用的策略类名。",
    "cli.opt.strategy_path": "指定额外的策略查找目录。",
    "cli.opt.freqaimodel": "指定 FreqAI 模型类名。",
    "cli.opt.freqaimodel_path": "指定额外的 FreqAI 模型查找目录。",
    "cli.opt.db_url": "指定交易数据库 URL (如 sqlite:///tradesv3.sqlite)。",
    "cli.opt.sd_notify": "向 systemd 发送状态通知。",
    "cli.opt.dry_run": "启用 Dry-Run 模拟交易模式 (不发起真实资金交易)。",
    "cli.opt.dry_run_wallet": "设置 Dry-Run 初始模拟资金余额。",
    "cli.opt.fee": "指定回测或 Dry-Run 使用的手续费率。",
    "cli.opt.timeframe": "指定策略时间周期 (例如 5m, 15m, 1h)。",
    "cli.opt.timerange": "指定数据时间范围 (例如 20260101-20260201)。",
    "cli.opt.max_open_trades": "设置最大同时持仓交易数。",
    "cli.opt.stake_amount": "设置单笔开仓投入金额。",
    "cli.opt.pairs": "限定处理的交易对列表。",
    "cli.opt.exchange": "指定交易所名称。",
    "cli.opt.trading_mode": "指定交易市场模式 (spot, margin, futures)。",
    "cli.opt.show_sensitive": "在输出配置时显示敏感字段 (默认脱敏隐藏)。",
    "cli.opt.epochs": "设置 Hyperopt 迭代轮数。",
    "cli.opt.spaces": "设置 Hyperopt 参数搜索空间。",
    # Telegram Bot command menu descriptions (set_my_commands)
    "tg.cmd.status": "查看当前持仓状态（可选 table 表格模式）",
    "tg.cmd.profit": "查看累计 PnL 与 ROI 收益统计",
    "tg.cmd.profit_long": "查看多头交易累计收益统计",
    "tg.cmd.profit_short": "查看空头交易累计收益统计",
    "tg.cmd.balance": "查看机器人管理的各币种资产余额",
    "tg.cmd.start": "启动交易循环",
    "tg.cmd.stop": "停止交易循环",
    "tg.cmd.pause": "暂停新开仓（继续管理已有持仓）",
    "tg.cmd.forceexit": "立即平仓指定交易或全部交易",
    "tg.cmd.forcelong": "立即手动开多单",
    "tg.cmd.forceshort": "立即手动开空单",
    "tg.cmd.reload_trade": "从交易所重新同步指定交易订单状态",
    "tg.cmd.trades": "查看最近已平仓交易记录",
    "tg.cmd.delete": "从数据库中删除指定交易记录",
    "tg.cmd.cancel_open_order": "取消指定交易的未成交挂单",
    "tg.cmd.performance": "查看按交易对分组的历史收益表现",
    "tg.cmd.entries": "查看按开仓标签统计的收益表现",
    "tg.cmd.exits": "查看按平仓原因统计的收益表现",
    "tg.cmd.mix_tags": "查看开仓标签与平仓原因组合表现",
    "tg.cmd.stats": "查看各平仓原因胜率与平均持仓时长",
    "tg.cmd.daily": "查看每日收益统计",
    "tg.cmd.weekly": "查看每周收益统计",
    "tg.cmd.monthly": "查看每月收益统计",
    "tg.cmd.count": "查看当前持仓数量与上限对比",
    "tg.cmd.locks": "查看当前处于风控锁定的交易对",
    "tg.cmd.unlock": "解除指定交易对或锁定 ID 的风控锁定",
    "tg.cmd.reload_config": "热重载配置文件",
    "tg.cmd.show_config": "查看当前运行配置摘要",
    "tg.cmd.whitelist": "查看当前交易对白名单",
    "tg.cmd.blacklist": "查看或添加交易对黑名单",
    "tg.cmd.blacklist_delete": "从黑名单中移除交易对",
    "tg.cmd.logs": "查看最新运行日志",
    "tg.cmd.health": "查看最近一次交易主循环心跳时间",
    "tg.cmd.help": "显示所有可用命令帮助",
    "tg.cmd.version": "查看 Freqtrade 与策略版本",
    "tg.cmd.marketdir": "查看或设置当前市场方向",
    "tg.cmd.order": "查看指定交易的订单明细",
    "tg.cmd.list_custom_data": "查看交易的自定义数据",
    "tg.cmd.tg_info": "显示当前 Telegram 会话配置信息",
    "tg.cmd.llm_status": "查看 LLM 运行状态、熔断器、延迟与各币种缓存",
    "tg.cmd.llm_health": "触发对当前 Provider 的探活检查，不下单",
    "tg.cmd.llm_reload": "热重载当前激活的 Prompt 与 Provider 状态",
    # Telegram /help text
    "tg.help.forcelong": (
        "<b>/forcelong &lt;pair&gt; [&lt;rate&gt;]:</b> "
        "<code>立即做多指定交易对。可选传入限价委托价格。</code>\n"
    ),
    "tg.help.forceshort": (
        "<b>/forceshort &lt;pair&gt; [&lt;rate&gt;]:</b> "
        "<code>立即做空指定交易对。可选传入限价委托价格。</code>\n"
    ),
    "tg.help.body": (
        "<i>机器人控制</i>\n"
        "------------\n"
        "<b>/start:</b> <code>启动交易循环</code>\n"
        "<b>/pause:</b> <code>暂停新开仓，继续优雅管理现有持仓</code>\n"
        "<b>/stop:</b> <code>停止交易循环</code>\n"
        "<b>/stopentry:</b> <code>停止新开仓，继续管理现有持仓</code>\n"
        "<b>/forceexit &lt;trade_id&gt;|all:</b> "
        "<code>无论盈亏立即平仓指定交易或全部持仓</code>\n"
        "<b>/fx &lt;trade_id&gt;|all:</b> <code>/forceexit 的简写别名</code>\n"
        "{force_enter_text}"
        "<b>/delete &lt;trade_id&gt;:</b> <code>从数据库中立即删除指定交易</code>\n"
        "<b>/reload_trade &lt;trade_id&gt;:</b> <code>从交易所重新同步该交易订单</code>\n"
        "<b>/cancel_open_order &lt;trade_id&gt;:</b> <code>取消该交易当前未成交挂单</code>\n"
        "<b>/coo &lt;trade_id&gt;|all:</b> <code>/cancel_open_order 的简写别名</code>\n"
        "<b>/whitelist [sorted] [baseonly]:</b> "
        "<code>查看当前白名单（支持排序或仅显示基础币种）</code>\n"
        "<b>/blacklist [pair]:</b> <code>查看当前黑名单，或向黑名单追加交易对</code>\n"
        "<b>/blacklist_delete [pairs]| /bl_delete [pairs]:</b> "
        "<code>从黑名单移除交易对（/reload_config 后重置）</code>\n"
        "<b>/reload_config:</b> <code>热重载配置文件</code>\n"
        "<b>/unlock &lt;pair|id&gt;:</b> <code>解除指定交易对或数字锁定 ID</code>\n"
        "<i>当前状态</i>\n"
        "------------\n"
        "<b>/show_config:</b> <code>查看当前运行配置</code>\n"
        "<b>/locks:</b> <code>查看当前被锁定的交易对</code>\n"
        "<b>/balance:</b> <code>查看机器人管理的各币种余额</code>\n"
        "<b>/balance full:</b> <code>查看账户全部币种余额</code>\n"
        "<b>/logs [limit]:</b> <code>查看最新日志（默认 10 条）</code>\n"
        "<b>/count:</b> <code>查看当前持仓数与最大持仓上限对比</code>\n"
        "<b>/health:</b> <code>查看最近主循环处理时间与启动时间</code>\n"
        "<b>/marketdir [long | short | even | none]:</b> <code>查看或更新当前市场方向</code>\n"
        "<b>/list_custom_data &lt;trade_id&gt; &lt;key&gt;:</b> "
        "<code>查看指定交易的自定义键值数据</code>\n"
        "<i>统计信息</i>\n"
        "------------\n"
        "<b>/status &lt;trade_id&gt;|[table]:</b> "
        "<code>列出当前持仓（支持指定 ID 或 table 表格视图）</code>\n"
        "<b>/entries &lt;pair|none&gt;:</b> <code>查看开仓标签收益表现</code>\n"
        "<b>/exits &lt;pair|none&gt;:</b> <code>查看平仓原因收益表现</code>\n"
        "<b>/mix_tags &lt;pair|none&gt;:</b> <code>查看开仓标签与平仓原因组合表现</code>\n"
        "<b>/trades [limit]:</b> <code>列出最近已平仓交易（默认 10 笔）</code>\n"
        "<b>/profit [&lt;n&gt;]:</b> <code>查看最近 n 天的累计 PnL 与 ROI 统计</code>\n"
        "<b>/profit_long [&lt;n&gt;]:</b> <code>查看最近 n 天的多头累计收益</code>\n"
        "<b>/profit_short [&lt;n&gt;]:</b> <code>查看最近 n 天的空头累计收益</code>\n"
        "<b>/performance:</b> <code>按交易对汇总历史已平仓表现</code>\n"
        "<b>/daily &lt;n&gt;:</b> <code>查看最近 n 天的每日盈亏</code>\n"
        "<b>/weekly &lt;n&gt;:</b> <code>查看最近 n 周的每周统计</code>\n"
        "<b>/monthly &lt;n&gt;:</b> <code>查看最近 n 月的每月统计</code>\n"
        "<b>/stats:</b> <code>按平仓原因统计胜负及平均持仓时长</code>\n"
        "<b>/help:</b> <code>显示本帮助信息</code>\n"
        "<b>/version:</b> <code>显示 Freqtrade 与策略版本</code>\n"
        "<i>LLM 智能决策</i>\n"
        "------------\n"
        "<b>/llm_status:</b> <code>查看 LLM 运行状态、熔断器、延迟与各币种缓存</code>\n"
        "<b>/llm_health:</b> <code>触发对当前 Provider 的探活检查，不下单</code>\n"
        "<b>/llm_reload:</b> <code>热重载当前激活的 Prompt 与 Provider 状态</code>\n"
    ),
    # Common labels & buttons
    "tg.btn.refresh": "刷新",
    "tg.btn.cancel": "取消",
    "tg.label.updated": "更新时间",
    "tg.label.status": "状态",
    "tg.label.continued": "续",
    "tg.label.dry_tag": "Dry-Run",
    "tg.label.demo_tag": "模拟盘",
    "tg.label.candle_ohlc": "K线 OHLC",
    "tg.msg.trade_id_missing": "未提供 Trade ID。",
    "tg.msg.no_open_trade": "当前没有持仓中的交易。",
    "tg.msg.which_trade": "请选择要平仓的交易：",
    "tg.msg.which_pair": "请选择要开仓的交易对：",
    "tg.msg.force_exit_canceled": "已取消强制平仓。",
    "tg.msg.force_exit_manual": "正在手动平仓交易 #{trade_id}, {pair}",
    "tg.msg.trade_not_found": "未找到交易 {trade_id}。",
    "tg.msg.force_enter_canceled": "已取消强制开仓。",
    "tg.msg.force_enter_manual": "正在手动执行 {order_side} 开仓: {pair}",
    "tg.msg.delete_manual_care": "请务必在交易所手动确认并处理对应资产。",
    "tg.msg.open_order_canceled": "未成交挂单已取消。",
    # Notification messages (entry / exit / liquidation / system)
    "tg.entry.1_enter": "新建交易",
    "tg.entry.1_entered": "新建交易已成交",
    "tg.entry.x_enter": "正在加仓",
    "tg.entry.x_entered": "加仓已成交",
    "tg.label.pair": "交易对",
    "tg.label.enter_tag": "开仓标签",
    "tg.label.exit_reason": "平仓原因",
    "tg.label.amount": "数量",
    "tg.label.direction": "方向",
    "tg.label.direction_long": "做多",
    "tg.label.direction_short": "做空",
    "tg.label.open_rate": "开仓价",
    "tg.label.close_rate": "平仓价",
    "tg.label.current_rate": "当前价",
    "tg.label.exit_rate": "出场价",
    "tg.label.open_date": "开仓时间",
    "tg.label.close_date": "平仓时间",
    "tg.label.total": "投入总额",
    "tg.label.new_total": "加仓后总额",
    "tg.label.remaining": "剩余仓位",
    "tg.label.duration": "持仓时长",
    "tg.label.duration_min": "{minutes:.1f} 分钟",
    "tg.exit.exited": "已平仓",
    "tg.exit.exiting": "正在平仓",
    "tg.exit.partially_exited": "部分已平仓",
    "tg.exit.partially_exiting": "正在部分平仓",
    "tg.exit.final_profit": "最终 PnL",
    "tg.exit.cumulative_profit": "累计 PnL",
    "tg.exit.profit": "已实现 PnL",
    "tg.exit.unrealized_profit": "未实现 PnL",
    "tg.exit.sub_profit": "子仓位已实现 PnL",
    "tg.exit.sub_unrealized_profit": "子仓位未实现 PnL",
    "tg.liq.cross_headline": (
        "\N{WARNING SIGN} <b>{exchange}:</b> {positions_at_risk}/{open_positions} 个持仓"
        "正在接近 Freqtrade 强平保护线\n"
        "{closest_kv} (#{trade_id})\n"
    ),
    "tg.liq.cross_advice": (
        "全仓模式下所有持仓共享保证金。追加保证金可远离强平保护线，否则 Freqtrade "
        "会在触及保护价时逐个平仓。"
    ),
    "tg.liq.isolated_headline": (
        "\N{WARNING SIGN} <b>{exchange}:</b> <code>{pair}</code> (#{trade_id}) 正在接近强平保护线\n"
    ),
    "tg.liq.isolated_advice": (
        "逐仓模式下该仓位保证金固定，向账户充值不会改变强平价格。请减仓、平仓，"
        "或直接在交易所为该仓位追加保证金。"
    ),
    "tg.liq.closest": "最近持仓",
    "tg.liq.stop": "强平保护价",
    "tg.liq.remaining_text": (
        "剩余可承受价格波动空间\n\n"
        "这是 Freqtrade 根据 <code>liquidation_buffer</code> 提前设置的内部强平保护线，"
        "并非交易所强平。\n{advice}"
    ),
    "tg.cancel.msg": (
        "\N{WARNING SIGN} <b>{exchange}:</b> 正在取消 {pair} (#{trade_id}) 的{partial}{side}挂单。"
        "原因: {reason}。"
    ),
    "tg.cancel.partial": "部分",
    "tg.cancel.enter": "开仓",
    "tg.cancel.exit": "平仓",
    "tg.protection.pair": (
        "<b>风控保护触发:</b> 因 {reason}，<code>{pair}</code> 将锁定至 "
        "<code>{lock_end_time}</code>。"
    ),
    "tg.protection.global": (
        "<b>全局风控保护触发:</b> 因 {reason}，<b>所有交易对</b>将锁定至 "
        "<code>{lock_end_time}</code>。"
    ),
    "tg.sys.status": "*状态:* `{status}`",
    "tg.sys.warning": "\N{WARNING SIGN} *告警:* `{status}`",
    "tg.sys.error": "\N{WARNING SIGN} *错误:* \n {status}",
    # /status & /status table
    "tg.status.trade_id": "Trade ID",
    "tg.status.since": "已开仓 {delta}",
    "tg.status.current_pair": "当前交易对",
    "tg.status.total_invested": "累计投入",
    "tg.status.num_entries": "加仓次数",
    "tg.status.num_exits": "减仓次数",
    "tg.status.unrealized_profit": "未实现 PnL",
    "tg.status.close_profit": "平仓 PnL",
    "tg.status.realized_profit": "已实现 PnL",
    "tg.status.total_profit": "总 PnL",
    "tg.status.liquidation": "强平价",
    "tg.status.initial_stoploss": "初始 StopLoss",
    "tg.status.stoploss": "StopLoss",
    "tg.status.stoploss_dist": "StopLoss 距离",
    "tg.status.open_order": "当前挂单",
    "tg.status_table.total": "合计",
    "tg.status_table.total_incl_realized": "(含已实现 PnL)",
    # /daily, /weekly, /monthly
    "tg.timeunit.days.header": "日期",
    "tg.timeunit.days.message": "每日",
    "tg.timeunit.days.unit": "天",
    "tg.timeunit.weeks.header": "周一",
    "tg.timeunit.weeks.message": "每周",
    "tg.timeunit.weeks.unit": "周（自周一起）",
    "tg.timeunit.months.header": "月份",
    "tg.timeunit.months.message": "每月",
    "tg.timeunit.months.unit": "月",
    "tg.timeunit.col_period": "{header} (笔数)",
    "tg.timeunit.col_profit_pct": "PnL %",
    "tg.timeunit.col_trades": "交易数",
    "tg.timeunit.title": "<b>最近 {timescale} {unit}的{message} PnL 统计</b>:\n<pre>{table}</pre>",
    # /profit
    "tg.profit.dir_long": "多头",
    "tg.profit.dir_short": "空头",
    "tg.profit.no_trades": "暂无{direction}交易。\n{started_kv}",
    "tg.profit.no_closed": "<code>暂无已平仓{direction}交易</code> \n",
    "tg.profit.closed_roi": "<b>ROI:</b> 已平仓{direction}交易",
    "tg.profit.all_roi": "<b>ROI:</b> 全部{direction}交易",
    "tg.profit.showing_since": "统计起始时间",
    "tg.profit.first_opened": "首笔交易开仓",
    "tg.profit.latest_opened": "最近交易开仓",
    "tg.profit.total_count": "总交易笔数",
    "tg.profit.bot_started": "机器人启动时间",
    "tg.profit.win_loss": "盈利 / 亏损",
    "tg.profit.winrate": "胜率",
    "tg.profit.expectancy": "期望收益 (盈亏比)",
    "tg.profit.avg_duration": "平均持仓时长",
    "tg.profit.best_pair": "最佳交易对",
    "tg.profit.trading_volume": "总成交额",
    "tg.profit.profit_factor": "盈利因子",
    "tg.profit.max_drawdown": "最大回撤",
    "tg.profit.current_drawdown": "当前回撤",
    "tg.profit.from": "从",
    "tg.profit.to": "至",
    # /stats
    "tg.stats.no_trades": "暂无交易。",
    "tg.stats.col_reason": "平仓原因",
    "tg.stats.col_exits": "次数",
    "tg.stats.col_wins": "盈利",
    "tg.stats.col_losses": "亏损",
    "tg.stats.wins": "盈利",
    "tg.stats.losses": "亏损",
    "tg.stats.avg_duration": "平均持仓时长",
    # /balance
    "tg.balance.dry_warning": "<b>提示:</b> 当前处于 Dry-Run 模式，以下为模拟余额。\n",
    "tg.balance.starting_cap": "初始资金",
    "tg.balance.available": "可用",
    "tg.balance.balance": "总额",
    "tg.balance.pending": "冻结",
    "tg.balance.bot_owned": "机器人托管",
    "tg.balance.est": "估值",
    "tg.balance.other_currencies": "其他小额币种",
    "tg.balance.estimated_value": "资产估值",
    "tg.balance.bot_managed_only": "（仅含机器人托管资产）",
    # /trades, /performance, /count, /locks, /whitelist, /blacklist, /order
    "tg.trades.col_close_date": "平仓时间",
    "tg.trades.col_pair_ls": "交易对 (ID 多/空)",
    "tg.trades.col_pair": "交易对 (ID)",
    "tg.trades.col_profit": "PnL ({stake_cur})",
    "tg.trades.title": "<b>最近 {count} 笔已平仓交易</b>:\n",
    "tg.perf.title": "<b>按交易对表现:</b>\n",
    "tg.perf.entries_title": "<b>按开仓标签表现:</b>\n",
    "tg.perf.exits_title": "<b>按平仓原因表现:</b>\n",
    "tg.perf.mix_title": "<b>按开仓标签 + 平仓原因组合表现:</b>\n",
    "tg.count.headers": "当前持仓|最大持仓|总投入",
    "tg.locks.none": "当前没有生效的风控锁定。",
    "tg.locks.col_id": "ID",
    "tg.locks.col_pair": "交易对",
    "tg.locks.col_until": "锁定至",
    "tg.locks.col_reason": "原因",
    "tg.whitelist.msg": "当前使用白名单策略 <code>{method}</code>，共 {length} 个交易对\n",
    "tg.blacklist.error": "错误: {msg}",
    "tg.blacklist.msg": "黑名单当前包含 {length} 个交易对\n",
    "tg.order.title": "<b>交易 #</b><code>{trade_id}</code><b> 订单列表</b>",
    "tg.order.title_cont": "<b>交易 #</b><code>{trade_id}</code><b> 订单列表 - 续</b>\n",
    "tg.order.entry": "开仓",
    "tg.order.exit": "平仓",
    "tg.order.avg_price": "成交均价",
    "tg.order.avg_side_price": "{wording}均价",
    "tg.order.from_first": "较首笔开仓价 {pct}",
    "tg.order.filled": "成交时间",
    # /health, /version, /show_config, /list_custom_data, /marketdir
    "tg.health.last_process": "最近主循环时间",
    "tg.health.bot_start": "首次启动时间",
    "tg.health.bot_startup": "最近重启时间",
    "tg.version.version": "版本",
    "tg.version.strategy_version": "策略版本",
    "tg.config.mode": "运行模式",
    "tg.config.live": "实盘",
    "tg.config.exchange": "交易所",
    "tg.config.market": "市场模式",
    "tg.config.stake_per_trade": "单笔投入",
    "tg.config.max_open_trades": "最大持仓数",
    "tg.config.min_roi": "最小 ROI",
    "tg.config.entry_pricing": "入场定价策略",
    "tg.config.exit_pricing": "出场定价策略",
    "tg.config.initial_stoploss": "初始 StopLoss",
    "tg.config.trailing_positive": "追踪止损正收益阈值",
    "tg.config.trailing_offset": "追踪止损触发偏移",
    "tg.config.trailing_only_offset": "仅在达到偏移后追踪",
    "tg.config.stoploss": "StopLoss",
    "tg.config.pa": "仓位调整",
    "tg.config.on": "开启",
    "tg.config.off": "关闭",
    "tg.config.max_pa": "最大加仓次数",
    "tg.config.timeframe": "时间周期",
    "tg.config.strategy": "策略",
    "tg.config.state": "当前状态",
    "tg.custom_data.found_one": "找到 1 条自定义数据：",
    "tg.custom_data.found_many": "找到多条自定义数据：",
    "tg.custom_data.key": "键",
    "tg.custom_data.type": "类型",
    "tg.custom_data.value": "值",
    "tg.custom_data.created": "创建时间",
    "tg.custom_data.updated": "更新时间",
    "tg.custom_data.dropped": "消息长度超出上限 ({limit})，已丢弃。",
    "tg.custom_data.not_found": "未找到 Trade ID <code>{trade_id}</code> 的自定义数据",
    "tg.custom_data.with_key": "（键: <code>{data_key}</code>）",
    "tg.marketdir.updated": "市场方向已从 <b>{old}</b> 更新为 <b>{new}</b>。",
    "tg.marketdir.invalid": "无效的市场方向。\n有效值: *long, short, even, none*",
    "tg.marketdir.current": "当前设置的市场方向: <b>{current}</b>",
    "tg.marketdir.usage": "/marketdir 用法错误。\n用法: */marketdir [short | long | even | none]*",
    # LLM Telegram commands
    "tg.llm.not_enabled": (
        "<b>LLM 模块未启用</b>\n"
        "请在配置中设置 <code>llm.enabled = true</code> 并配置可用 Provider 后重试。"
    ),
    "tg.llm.status_title": "<b>LLM 运行状态</b>",
    "tg.llm.status_runtime": "运行状态",
    "tg.llm.runtime_attached": "已挂载",
    "tg.llm.runtime_detached": "未挂载",
    "tg.llm.circuit": "熔断器状态",
    "tg.llm.consecutive_failures": "连续失败次数",
    "tg.llm.provider": "当前 Provider",
    "tg.llm.model": "模型",
    "tg.llm.prompt": "当前 Prompt",
    "tg.llm.latency": "延迟 P50 / P95",
    "tg.llm.requests_1h": "近 1 小时请求 / 错误率",
    "tg.llm.pair_cache": "各币种缓存状态",
    "tg.llm.no_pair_cache": "暂无各币种决策缓存。",
    "tg.llm.health_title": "<b>LLM Provider 探活结果</b>",
    "tg.llm.health_ok": "探活成功",
    "tg.llm.health_fail": "探活失败",
    "tg.llm.health_json": "JSON 支持",
    "tg.llm.yes": "是",
    "tg.llm.no": "否",
    "tg.llm.reload_title": "<b>LLM 热重载完成</b>",
    "tg.llm.reload_msg": "已重新加载当前激活的 Prompt 与 Provider 状态。",
}
