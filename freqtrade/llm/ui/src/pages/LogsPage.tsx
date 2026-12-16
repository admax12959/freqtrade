import React, { useCallback, useEffect, useState } from 'react';
import {
  EyeOutlined,
  ReloadOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import {
  Alert,
  App,
  Badge,
  Button,
  Card,
  Col,
  Empty,
  Form,
  Input,
  InputNumber,
  Row,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { llmApi } from '../api/client';
import type {
  LlmLogDetail,
  LlmLogsQuery,
  LlmLogSummary,
  LlmStatusResponse,
  PairFreshnessItem,
} from '../api/types';
import { DecisionCardDrawer } from '../components/DecisionCardDrawer';
import {
  actionTagMeta,
  circuitTagMeta,
  formatDateTime,
  formatMs,
  formatNum,
  formatRatioPct,
  formatVersion,
  gateTagMeta,
  hasErrorClass,
  shortHash,
} from '../utils/format';

interface LogFilterForm {
  pair?: string;
  error_class?: string;
  action?: string;
  gate_outcome?: string;
  prompt_hash?: string;
  trade_id?: number;
}

export const LogsPage: React.FC = () => {
  const { message } = App.useApp();
  const [filterForm] = Form.useForm<LogFilterForm>();

  const [statusData, setStatusData] = useState<LlmStatusResponse | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);

  const [logs, setLogs] = useState<LlmLogSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [logsLoading, setLogsLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [filters, setFilters] = useState<LogFilterForm>({});
  const [autoRefresh, setAutoRefresh] = useState(false);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailData, setDetailData] = useState<LlmLogDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  const loadStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const res = await llmApi.getStatus();
      setStatusData(res);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载运行状态失败');
    } finally {
      setStatusLoading(false);
    }
  }, [message]);

  const loadLogs = useCallback(
    async (targetPage = page, targetSize = pageSize, targetFilters = filters) => {
      setLogsLoading(true);
      try {
        const query: LlmLogsQuery = {
          limit: targetSize,
          offset: (targetPage - 1) * targetSize,
          pair: targetFilters.pair?.trim() || undefined,
          error_class: targetFilters.error_class?.trim() || undefined,
          action: targetFilters.action || undefined,
          gate_outcome: targetFilters.gate_outcome || undefined,
          prompt_hash: targetFilters.prompt_hash?.trim() || undefined,
          trade_id: targetFilters.trade_id ?? undefined,
        };
        const res = await llmApi.listLogs(query);
        setLogs(res.items || []);
        setTotal(res.total ?? 0);
      } catch (err) {
        message.error(err instanceof Error ? err.message : '加载请求记录失败');
      } finally {
        setLogsLoading(false);
      }
    },
    [filters, message, page, pageSize],
  );

  useEffect(() => {
    void loadStatus();
    void loadLogs(1, pageSize, {});
  }, [loadStatus]);

  useEffect(() => {
    if (!autoRefresh) {
      return;
    }
    const timer = window.setInterval(() => {
      void loadStatus();
      void loadLogs(page, pageSize, filters);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [autoRefresh, filters, loadLogs, loadStatus, page, pageSize]);

  const handleSearch = (values: LogFilterForm) => {
    setFilters(values);
    setPage(1);
    void loadLogs(1, pageSize, values);
  };

  const handleResetFilters = () => {
    filterForm.resetFields();
    setFilters({});
    setPage(1);
    void loadLogs(1, pageSize, {});
  };

  const openDetail = async (traceId: string) => {
    setDrawerOpen(true);
    setDetailLoading(true);
    setDetailData(null);
    setDetailError(null);
    try {
      const detail = await llmApi.getLogDetail(traceId);
      setDetailData(detail);
    } catch (err) {
      setDetailError(err instanceof Error ? err.message : '加载决策详情失败');
    } finally {
      setDetailLoading(false);
    }
  };

  const cbMeta = circuitTagMeta(statusData?.circuit_state);

  const freshnessColumns: ColumnsType<PairFreshnessItem> = [
    {
      title: '交易对',
      dataIndex: 'pair',
      render: (pair: string) => <Typography.Text strong>{pair}</Typography.Text>,
    },
    {
      title: '最新决策',
      key: 'action',
      render: (_, r) => {
        const meta = actionTagMeta(r.action);
        return (
          <Space size={4}>
            <Tag color={meta.color}>{meta.label}</Tag>
            {r.confidence !== null && r.confidence !== undefined && (
              <Typography.Text type="secondary">({formatNum(r.confidence, 2)})</Typography.Text>
            )}
          </Space>
        );
      },
    },
    {
      title: '缓存 TTL 年龄',
      dataIndex: 'age_secs',
      render: (age: number | null, r) => (
        <Space size={4}>
          <span>{age !== null && age !== undefined ? `${Math.round(age)} 秒` : '-'}</span>
          <Tag color={r.is_actionable ? 'green' : 'orange'}>
            {r.is_actionable ? 'TTL 有效' : '已过期/不可用'}
          </Tag>
        </Space>
      ),
    },
    {
      title: '最近 K 线时间',
      dataIndex: 'last_candle_ts',
      render: (ts) => formatDateTime(ts),
    },
    {
      title: '异常分类',
      dataIndex: 'error_class',
      render: (ec: string | null) =>
        hasErrorClass(ec) ? <Tag color="red">{ec}</Tag> : <Tag color="success">正常</Tag>,
    },
  ];

  const logColumns: ColumnsType<LlmLogSummary> = [
    {
      title: '时间 (UTC) / Trace ID',
      key: 'ts',
      width: 210,
      render: (_, r) => (
        <Space direction="vertical" size={0}>
          <span>{formatDateTime(r.ts_utc)}</span>
          <Typography.Text type="secondary" code style={{ fontSize: 12 }}>
            {shortHash(r.trace_id, 12)}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '交易对 / 周期',
      key: 'pair',
      width: 150,
      render: (_, r) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{r.pair}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {r.timeframe} · Prompt {shortHash(r.prompt_hash)}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '决策动作 / 置信度',
      key: 'action',
      width: 165,
      render: (_, r) => {
        const meta = actionTagMeta(r.action);
        return (
          <Space direction="vertical" size={2}>
            <Tag color={meta.color}>{meta.label}</Tag>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              置信 {formatNum(r.confidence, 2)} · 仓位缩放 {formatNum(r.risk_scale, 2)}
            </Typography.Text>
          </Space>
        );
      },
    },
    {
      title: '风控门禁 / 关联交易',
      key: 'gate',
      width: 170,
      render: (_, r) => {
        const gMeta = gateTagMeta(r.gate_outcome);
        return (
          <Space direction="vertical" size={2}>
            {r.gate_outcome ? <Tag color={gMeta.color}>{gMeta.label}</Tag> : <Tag>-</Tag>}
            {r.linked_trade_id ? (
              <Tag color="geekblue">Trade #{r.linked_trade_id}</Tag>
            ) : (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                未成交
              </Typography.Text>
            )}
          </Space>
        );
      },
    },
    {
      title: '延迟 / Token',
      key: 'perf',
      width: 150,
      render: (_, r) => (
        <Space direction="vertical" size={0} style={{ fontSize: 12 }}>
          <span>耗时：{formatMs(r.total_ms)}</span>
          <Typography.Text type="secondary">
            Token：{r.prompt_tokens ?? '-'} / {r.completion_tokens ?? '-'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '状态 / 错误分类',
      key: 'err',
      width: 160,
      render: (_, r) =>
        hasErrorClass(r.error_class) ? (
          <Tag color="red">
            {r.error_class}
            {r.http_status ? ` (${r.http_status})` : ''}
          </Tag>
        ) : (
          <Tag color="success">成功</Tag>
        ),
    },
    {
      title: '详情',
      key: 'op',
      width: 90,
      render: (_, r) => (
        <Button
          size="small"
          icon={<EyeOutlined />}
          onClick={(e) => {
            e.stopPropagation();
            void openDetail(r.trace_id);
          }}
        >
          卡片
        </Button>
      ),
    },
  ];

  const errorBreakdown = statusData?.error_counts_1h
    ? Object.entries(statusData.error_counts_1h)
        .map(([k, v]) => `${k}: ${v}`)
        .join('，')
    : '无异常';

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      {statusData && !statusData.runtime_attached && (
        <Alert
          type="warning"
          showIcon
          message="当前处于独立 Webserver 模式或 LLM 运行时未挂载"
          description="您仍可查阅历史请求日志、配置 Provider / Prompt 并执行离线测评；实时交易缓存新鲜度仅在实盘 / Dry-Run 交易进程挂载后更新。"
        />
      )}

      <Row gutter={[16, 16]}>
        <Col xs={24} sm={12} lg={6}>
          <Card loading={statusLoading}>
            <Statistic
              title={
                <Tooltip title="连续超时或解析失败达到阈值时自动熔断，放行保守降级或拒绝新开仓">
                  <span>熔断器状态</span>
                </Tooltip>
              }
              value={cbMeta.label}
              prefix={<Badge status={cbMeta.status} />}
              valueStyle={{ fontSize: 18 }}
            />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              连续失败：{statusData?.consecutive_failures ?? 0} 次 · 运行时：
              {statusData?.runtime_attached ? '已挂载' : '未挂载'}
            </Typography.Text>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card loading={statusLoading}>
            <Statistic
              title="当前 Provider 与 Prompt Hash"
              value={statusData?.active_provider?.name || '未激活'}
              valueStyle={{ fontSize: 18 }}
            />
            <Space size={6} style={{ marginTop: 4 }}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {statusData?.active_provider?.model || '-'}
              </Typography.Text>
              {statusData?.active_prompt && (
                <Tag color="blue">
                  {statusData.active_prompt.profile} {formatVersion(statusData.active_prompt.version)} (
                  {shortHash(statusData.active_prompt.prompt_hash)})
                </Tag>
              )}
            </Space>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card loading={statusLoading}>
            <Statistic
              title={
                <Tooltip title="最近 1 小时内所有推理请求的总耗时中位数 (P50) 与 95 分位 (P95)">
                  <span>近 1 小时 P50 / P95 延迟</span>
                </Tooltip>
              }
              value={`${formatMs(statusData?.latency_p50_ms)} / ${formatMs(statusData?.latency_p95_ms)}`}
              valueStyle={{ fontSize: 18 }}
            />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              近 1 小时总请求：{statusData?.total_requests_1h ?? 0} 次
            </Typography.Text>
          </Card>
        </Col>

        <Col xs={24} sm={12} lg={6}>
          <Card loading={statusLoading}>
            <Tooltip title={`错误分布：${errorBreakdown || '无'}`}>
              <Statistic
                title="近 1 小时错误率"
                value={formatRatioPct(statusData?.error_rate_1h ?? 0)}
                valueStyle={{
                  fontSize: 18,
                  color: (statusData?.error_rate_1h ?? 0) > 0.1 ? '#cf1322' : '#3f8600',
                }}
              />
            </Tooltip>
            <Typography.Text type="secondary" ellipsis style={{ fontSize: 12, display: 'block' }}>
              分布：{errorBreakdown || '无异常'}
            </Typography.Text>
          </Card>
        </Col>
      </Row>

      <Card
        size="small"
        title="各交易对缓存新鲜度（TTL 监控）"
        extra={
          <Space>
            <Typography.Text type="secondary">每 10 秒自动刷新</Typography.Text>
            <Switch checked={autoRefresh} onChange={setAutoRefresh} />
            <Button
              size="small"
              icon={<ReloadOutlined />}
              onClick={() => {
                void loadStatus();
                void loadLogs(page, pageSize, filters);
              }}
            >
              立即刷新
            </Button>
          </Space>
        }
      >
        <Table<PairFreshnessItem>
          rowKey="pair"
          size="small"
          loading={statusLoading}
          columns={freshnessColumns}
          dataSource={statusData?.pair_freshness || []}
          pagination={false}
          locale={{ emptyText: <Empty description="暂无各交易对实时缓存快照" /> }}
        />
      </Card>

      <Card title="LLM 推理请求审计日志（点击行查看 DecisionCard 详情）">
        <Form<LogFilterForm>
          form={filterForm}
          layout="inline"
          onFinish={handleSearch}
          style={{ marginBottom: 16, rowGap: 8 }}
        >
          <Form.Item name="pair" label="交易对">
            <Input placeholder="BTC/USDT:USDT" allowClear style={{ width: 150 }} />
          </Form.Item>
          <Form.Item name="action" label="动作">
            <Select
              allowClear
              placeholder="全部"
              style={{ width: 110 }}
              options={[
                { label: 'long', value: 'long' },
                { label: 'short', value: 'short' },
                { label: 'exit', value: 'exit' },
                { label: 'hold', value: 'hold' },
              ]}
            />
          </Form.Item>
          <Form.Item name="gate_outcome" label="门禁结果">
            <Select
              allowClear
              placeholder="全部"
              style={{ width: 130 }}
              options={[
                { label: 'approved', value: 'approved' },
                { label: 'blocked', value: 'blocked' },
                { label: 'degraded', value: 'degraded' },
                { label: 'none', value: 'none' },
              ]}
            />
          </Form.Item>
          <Form.Item name="error_class" label="错误分类">
            <Input placeholder="如 TIMEOUT / INVALID_JSON" allowClear style={{ width: 165 }} />
          </Form.Item>
          <Form.Item name="prompt_hash" label="Prompt Hash">
            <Input placeholder="前几位或完整 Hash" allowClear style={{ width: 140 }} />
          </Form.Item>
          <Form.Item name="trade_id" label="Trade ID">
            <InputNumber placeholder="订单号" min={1} style={{ width: 100 }} />
          </Form.Item>
          <Form.Item>
            <Space>
              <Button type="primary" htmlType="submit" icon={<SearchOutlined />}>
                筛选
              </Button>
              <Button onClick={handleResetFilters}>重置</Button>
            </Space>
          </Form.Item>
        </Form>

        <Table<LlmLogSummary>
          rowKey="trace_id"
          loading={logsLoading}
          columns={logColumns}
          dataSource={logs}
          onRow={(record) => ({
            onClick: () => void openDetail(record.trace_id),
            style: { cursor: 'pointer' },
          })}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 条推理记录`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage);
              setPageSize(nextSize);
              void loadLogs(nextPage, nextSize, filters);
            },
          }}
          locale={{ emptyText: <Empty description="暂无符合条件的请求记录" /> }}
        />
      </Card>

      <DecisionCardDrawer
        open={drawerOpen}
        loading={detailLoading}
        detail={detailData}
        error={detailError}
        onClose={() => setDrawerOpen(false)}
      />
    </Space>
  );
};
