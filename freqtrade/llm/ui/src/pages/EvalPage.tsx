import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircleOutlined,
  ExperimentOutlined,
  EyeOutlined,
  PlusOutlined,
  ReloadOutlined,
  StopOutlined,
  TrophyOutlined,
} from '@ant-design/icons';
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Descriptions,
  Divider,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { llmApi } from '../api/client';
import type {
  EntityId,
  EvalRunCreatePayload,
  EvalRunOut,
  EvalSampleOut,
  LiveAttributionGroup,
  LiveAttributionResponse,
  PromptVersionOut,
  ProviderOut,
} from '../api/types';
import {
  actionTagMeta,
  evalStatusMeta,
  formatDateTime,
  formatMs,
  formatNum,
  formatPct,
  formatRatioPct,
  formatVersion,
  hasErrorClass,
  safeJsonStringify,
  shortHash,
} from '../utils/format';

export const EvalPage: React.FC = () => {
  const { message } = App.useApp();
  const [runForm] = Form.useForm<EvalRunCreatePayload>();

  // Reference options
  const [providers, setProviders] = useState<ProviderOut[]>([]);
  const [prompts, setPrompts] = useState<PromptVersionOut[]>([]);

  // Live attribution state
  const [attrLoading, setAttrLoading] = useState(false);
  const [attrData, setAttrData] = useState<LiveAttributionResponse | null>(null);
  const [attrPromptFilter, setAttrPromptFilter] = useState<string | undefined>(undefined);
  const [attrProviderFilter, setAttrProviderFilter] = useState<EntityId | undefined>(undefined);

  // Offline A/B runs state
  const [runs, setRuns] = useState<EvalRunOut[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const createLockRef = useRef(false);

  // Samples / metrics drawer state
  const [samplesDrawerOpen, setSamplesDrawerOpen] = useState(false);
  const [activeRun, setActiveRun] = useState<EvalRunOut | null>(null);
  const [samples, setSamples] = useState<EvalSampleOut[]>([]);
  const [samplesTotal, setSamplesTotal] = useState(0);
  const [samplesPage, setSamplesPage] = useState(1);
  const [samplesLoading, setSamplesLoading] = useState(false);

  const loadRefs = useCallback(async () => {
    try {
      const [provRes, promptRes] = await Promise.all([
        llmApi.listProviders(),
        llmApi.listPrompts(),
      ]);
      setProviders(provRes.providers || []);
      setPrompts(promptRes.prompts || []);
    } catch {
      // Errors handled on main fetches
    }
  }, []);

  const loadAttribution = useCallback(async () => {
    setAttrLoading(true);
    try {
      const res = await llmApi.getLiveAttribution({
        prompt_hash: attrPromptFilter || undefined,
        provider_id: attrProviderFilter,
      });
      setAttrData(res);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载实盘归因指标失败');
    } finally {
      setAttrLoading(false);
    }
  }, [attrPromptFilter, attrProviderFilter, message]);

  const loadRuns = useCallback(async (silent = false) => {
    if (!silent) {
      setRunsLoading(true);
    }
    try {
      const res = await llmApi.listEvalRuns();
      setRuns(res.runs || []);
    } catch (err) {
      if (!silent) {
        message.error(err instanceof Error ? err.message : '加载 A/B 测评任务失败');
      }
    } finally {
      if (!silent) {
        setRunsLoading(false);
      }
    }
  }, [message]);

  useEffect(() => {
    void loadRefs();
    void loadAttribution();
    void loadRuns();
  }, [loadAttribution, loadRefs, loadRuns]);

  const hasActiveRun = useMemo(
    () => runs.some((r) => !evalStatusMeta(r.status).isTerminal),
    [runs],
  );

  useEffect(() => {
    if (!hasActiveRun) {
      return;
    }
    const timer = window.setInterval(() => {
      void loadRuns(true);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasActiveRun, loadRuns]);

  const openCreateModal = () => {
    runForm.resetFields();
    const activeProv = providers.find((p) => p.is_active) || providers[0];
    const activePrompt = prompts.find((p) => p.is_active) || prompts[0];
    const otherPrompt = prompts.find((p) => p.id !== activePrompt?.id);
    runForm.setFieldsValue({
      name: `A/B 回放测评 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`,
      arm_a_provider_id: activeProv?.id,
      arm_a_prompt_id: activePrompt?.id,
      arm_b_provider_id: otherPrompt ? activeProv?.id : undefined,
      arm_b_prompt_id: otherPrompt?.id,
      limit: 50,
      fee_stress_multiplier: 1.5,
      min_samples: 30,
      max_json_error_rate: 0.05,
    });
    setCreateOpen(true);
  };

  const handleCreateRun = async () => {
    if (createLockRef.current) {
      return;
    }
    let values: EvalRunCreatePayload;
    try {
      values = await runForm.validateFields();
    } catch {
      return;
    }
    createLockRef.current = true;
    setCreating(true);
    try {
      await llmApi.createEvalRun({
        ...values,
        name: values.name.trim(),
        pair: values.pair?.trim() || undefined,
      });
      message.success('已提交离线 A/B 回放测评任务（将自动在 GPU 空闲时低优先级执行）');
      setCreateOpen(false);
      await loadRuns();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '发起测评任务失败');
    } finally {
      createLockRef.current = false;
      setCreating(false);
    }
  };

  const handleCancelRun = async (run: EvalRunOut) => {
    try {
      await llmApi.cancelEvalRun(run.id);
      message.success(`已请求取消测评任务「${run.name}」`);
      await loadRuns();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '取消测评任务失败');
    }
  };

  const openSamplesDrawer = async (run: EvalRunOut, pageNum = 1) => {
    setActiveRun(run);
    setSamplesDrawerOpen(true);
    setSamplesPage(pageNum);
    setSamplesLoading(true);
    try {
      const [latestRun, samplesRes] = await Promise.all([
        llmApi.getEvalRun(run.id),
        llmApi.getEvalRunSamples(run.id, 100, (pageNum - 1) * 100),
      ]);
      setActiveRun(latestRun);
      setSamples(samplesRes.items || []);
      setSamplesTotal(samplesRes.total ?? 0);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载测评样本明细失败');
    } finally {
      setSamplesLoading(false);
    }
  };

  const resolveWinnerPromptId = (run: EvalRunOut): EntityId | null => {
    const metrics = run.summary_metrics as Record<string, unknown> | null;
    if (metrics) {
      const explicit = metrics.winner_prompt_id ?? metrics.winning_prompt_id ?? metrics.recommended_prompt_id;
      if (typeof explicit === 'number' || typeof explicit === 'string') {
        return explicit;
      }
      if (metrics.winner_arm === 'B' && run.arm_b_prompt_id !== null && run.arm_b_prompt_id !== undefined) {
        return run.arm_b_prompt_id;
      }
      if (metrics.winner_arm === 'A') {
        return run.arm_a_prompt_id;
      }
    }
    if (run.passed_gates && run.arm_b_prompt_id !== null && run.arm_b_prompt_id !== undefined) {
      return run.arm_b_prompt_id;
    }
    return null;
  };

  const handleActivateWinnerPrompt = async (promptId: EntityId) => {
    try {
      const activated = await llmApi.activatePrompt(promptId);
      message.success(
        `已一键热激活胜出提示词：${activated.profile} ${formatVersion(activated.version)} (${shortHash(activated.prompt_hash)})`,
      );
      await loadRefs();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '激活胜出提示词失败');
    }
  };

  const promptLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    prompts.forEach((p) => {
      map.set(String(p.id), `${p.profile} ${formatVersion(p.version)} (${shortHash(p.prompt_hash)})`);
    });
    return map;
  }, [prompts]);

  const providerLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    providers.forEach((p) => {
      map.set(String(p.id), `${p.name}`);
    });
    return map;
  }, [providers]);

  const summary = attrData?.summary;

  const groupColumns: ColumnsType<LiveAttributionGroup> = [
    {
      title: 'Prompt Hash',
      dataIndex: 'prompt_hash',
      render: (h: string) => (
        <Tag color="blue">
          <Typography.Text copyable={{ text: h }}>{shortHash(h)}</Typography.Text>
        </Tag>
      ),
    },
    {
      title: 'Provider',
      dataIndex: 'provider_id',
      render: (id: EntityId) => providerLabelMap.get(String(id)) || `Provider #${id}`,
    },
    {
      title: '成交笔数',
      dataIndex: 'trades',
    },
    {
      title: '已实现 PnL',
      dataIndex: 'realized_pnl_abs',
      render: (v: number) => (
        <Typography.Text style={{ color: v >= 0 ? '#3f8600' : '#cf1322', fontWeight: 600 }}>
          {v >= 0 ? '+' : ''}
          {formatNum(v, 4)}
        </Typography.Text>
      ),
    },
    {
      title: '胜率',
      dataIndex: 'win_rate',
      render: (v: number | null) => formatRatioPct(v),
    },
    {
      title: '平均 MFE / MAE',
      key: 'maemfe',
      render: (_, r) => `${formatPct(r.avg_mfe_pct)} / ${formatPct(r.avg_mae_pct)}`,
    },
    {
      title: 'filter_alpha (+4 bar)',
      dataIndex: 'filter_alpha_4',
      render: (v: number | null) => formatRatioPct(v, 3),
    },
    {
      title: '避坑率 (+4 bar)',
      dataIndex: 'dodged_loss_rate_4',
      render: (v: number | null) => formatRatioPct(v),
    },
  ];

  const runColumns: ColumnsType<EvalRunOut> = [
    {
      title: '任务名称 / 时间',
      key: 'name',
      render: (_, r) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{r.name}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            #{r.id} · 开始：{formatDateTime(r.started_at)}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '对照组配置 (Arm A vs Arm B)',
      key: 'arms',
      render: (_, r) => (
        <Space direction="vertical" size={2} style={{ fontSize: 12 }}>
          <span>
            <Tag color="blue">Arm A</Tag>
            {providerLabelMap.get(String(r.arm_a_provider_id)) || `P#${r.arm_a_provider_id}`} /{' '}
            {promptLabelMap.get(String(r.arm_a_prompt_id)) || `Prompt#${r.arm_a_prompt_id}`}
          </span>
          {r.arm_b_prompt_id ? (
            <span>
              <Tag color="purple">Arm B</Tag>
              {providerLabelMap.get(String(r.arm_b_provider_id ?? r.arm_a_provider_id)) ||
                `P#${r.arm_b_provider_id}`} /{' '}
              {promptLabelMap.get(String(r.arm_b_prompt_id)) || `Prompt#${r.arm_b_prompt_id}`}
            </span>
          ) : (
            <Typography.Text type="secondary">单臂基线测评</Typography.Text>
          )}
        </Space>
      ),
    },
    {
      title: '执行进度',
      key: 'progress',
      width: 200,
      render: (_, r) => {
        const sMeta = evalStatusMeta(r.status);
        const pct = r.total_samples > 0 ? Math.round((r.completed_samples / r.total_samples) * 100) : 0;
        return (
          <Space direction="vertical" size={2} style={{ width: '100%' }}>
            <Space size={6}>
              <Tag color={sMeta.color}>{sMeta.label}</Tag>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {r.completed_samples}/{r.total_samples}
              </Typography.Text>
            </Space>
            <Progress percent={pct} size="small" status={r.status === 'failed' ? 'exception' : undefined} />
          </Space>
        );
      },
    },
    {
      title: '晋级门槛判定',
      key: 'gates',
      width: 220,
      render: (_, r) => (
        <Space direction="vertical" size={2}>
          {r.passed_gates === true ? (
            <Tag color="success" icon={<CheckCircleOutlined />}>
              通过门槛
            </Tag>
          ) : r.passed_gates === false ? (
            <Tag color="error">未通过门槛</Tag>
          ) : (
            <Tag>待判定</Tag>
          )}
          {r.gate_reasons && r.gate_reasons.length > 0 && (
            <Tooltip title={r.gate_reasons.join('；')}>
              <Typography.Text type="secondary" ellipsis style={{ maxWidth: 200, fontSize: 12 }}>
                {r.gate_reasons[0]}
              </Typography.Text>
            </Tooltip>
          )}
          {r.error_msg && (
            <Typography.Text type="danger" style={{ fontSize: 12 }}>
              {r.error_msg}
            </Typography.Text>
          )}
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 240,
      render: (_, r) => {
        const sMeta = evalStatusMeta(r.status);
        const winnerId = resolveWinnerPromptId(r);
        return (
          <Space wrap size="small">
            <Button size="small" icon={<EyeOutlined />} onClick={() => void openSamplesDrawer(r, 1)}>
              详情
            </Button>
            {!sMeta.isTerminal && (
              <Popconfirm
                title="确认取消该离线回放任务？"
                onConfirm={() => void handleCancelRun(r)}
              >
                <Button size="small" danger icon={<StopOutlined />}>
                  取消
                </Button>
              </Popconfirm>
            )}
            {winnerId !== null && (
              <Popconfirm
                title="一键激活胜出提示词？"
                description={`将热切换实盘提示词为 ${promptLabelMap.get(String(winnerId)) || `Prompt #${winnerId}`}`}
                onConfirm={() => void handleActivateWinnerPrompt(winnerId)}
              >
                <Button size="small" type="primary" icon={<TrophyOutlined />}>
                  激活胜出提示词
                </Button>
              </Popconfirm>
            )}
          </Space>
        );
      },
    },
  ];

  const sampleColumns: ColumnsType<EvalSampleOut> = [
    {
      title: '实验组',
      dataIndex: 'arm',
      width: 80,
      render: (arm: string) => <Tag color={arm === 'B' ? 'purple' : 'blue'}>Arm {arm}</Tag>,
    },
    {
      title: '交易对 / K 线时间',
      key: 'pair',
      render: (_, s) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{s.pair}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {formatDateTime(s.candle_ts)}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '决策 / 置信度',
      key: 'action',
      render: (_, s) => {
        const meta = actionTagMeta(s.action);
        return (
          <Space size={4}>
            <Tag color={meta.color}>{meta.label}</Tag>
            <span>{formatNum(s.confidence, 2)}</span>
          </Space>
        );
      },
    },
    {
      title: '前向收益 (+1/+4/+12 bar)',
      key: 'fwd',
      render: (_, s) => (
        <Typography.Text style={{ fontSize: 12 }}>
          {formatRatioPct(s.forward_ret_1)} / {formatRatioPct(s.forward_ret_4)} /{' '}
          {formatRatioPct(s.forward_ret_12)}
        </Typography.Text>
      ),
    },
    {
      title: '模拟 PnL (bps)',
      dataIndex: 'sim_pnl_bps',
      render: (bps: number | null) =>
        bps !== null && bps !== undefined ? (
          <Typography.Text style={{ color: bps >= 0 ? '#3f8600' : '#cf1322' }}>
            {bps >= 0 ? '+' : ''}
            {formatNum(bps, 1)} bps
          </Typography.Text>
        ) : (
          '-'
        ),
    },
    {
      title: '耗时 / 异常',
      key: 'err',
      render: (_, s) =>
        hasErrorClass(s.error_class) ? (
          <Tag color="red">{s.error_class}</Tag>
        ) : (
          <span>{formatMs(s.total_ms)}</span>
        ),
    },
  ];

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      {/* 上半区：实盘 / Dry-Run 归因 */}
      <Card
        title="实盘 / Dry-Run 决策归因与反事实评估"
        extra={
          <Space wrap>
            <Select
              allowClear
              placeholder="按 Prompt Hash 筛选"
              style={{ width: 210 }}
              value={attrPromptFilter}
              onChange={setAttrPromptFilter}
              options={prompts.map((p) => ({
                label: `${p.profile} ${formatVersion(p.version)} (${shortHash(p.prompt_hash)})`,
                value: p.prompt_hash,
              }))}
            />
            <Select
              allowClear
              placeholder="按 Provider 筛选"
              style={{ width: 180 }}
              value={attrProviderFilter}
              onChange={setAttrProviderFilter}
              options={providers.map((p) => ({ label: p.name, value: p.id }))}
            />
            <Button icon={<ReloadOutlined />} onClick={() => void loadAttribution()} loading={attrLoading}>
              刷新归因
            </Button>
          </Space>
        }
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Alert
            type="warning"
            showIcon
            message="反事实归因口径说明（必读）"
            description={
              summary?.counterfactual_note || '无杠杆收盘前向收益，不含盘中止损与资金费率'
            }
          />

          <Row gutter={[16, 16]}>
            <Col xs={24} sm={12} lg={6}>
              <Card size="small" loading={attrLoading}>
                <Statistic
                  title="已实现 PnL（关联成交）"
                  value={summary ? formatNum(summary.realized_pnl_abs, 4) : '-'}
                  valueStyle={{
                    color: (summary?.realized_pnl_abs ?? 0) >= 0 ? '#3f8600' : '#cf1322',
                  }}
                />
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  关联成交 {summary?.linked_trades ?? 0} 笔 / 总决策 {summary?.total_decisions ?? 0} 次
                </Typography.Text>
              </Card>
            </Col>

            <Col xs={24} sm={12} lg={6}>
              <Card size="small" loading={attrLoading}>
                <Statistic
                  title="胜率 / 盈亏比"
                  value={`${formatRatioPct(summary?.win_rate)} / ${formatNum(summary?.profit_factor, 2)}`}
                />
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  单笔平均收益率：{formatPct(summary?.avg_profit_pct)}
                </Typography.Text>
              </Card>
            </Col>

            <Col xs={24} sm={12} lg={6}>
              <Card size="small" loading={attrLoading}>
                <Statistic
                  title={
                    <Tooltip title="MFE 为持仓期间最大有利浮动偏移，MAE 为最大不利回撤偏移">
                      <span>平均 MFE / MAE</span>
                    </Tooltip>
                  }
                  value={`${formatPct(summary?.avg_mfe_pct)} / ${formatPct(summary?.avg_mae_pct)}`}
                />
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  放行 {summary?.approved_count ?? 0} · 拦截 {summary?.blocked_count ?? 0} · 降级{' '}
                  {summary?.degraded_count ?? 0}
                </Typography.Text>
              </Card>
            </Col>

            <Col xs={24} sm={12} lg={6}>
              <Card size="small" loading={attrLoading}>
                <Statistic
                  title={
                    <Tooltip title="filter_alpha = 放行信号前向收益均值 - 拦截信号前向收益均值；避坑率 = 被拦截信号实际录得负收益的比例">
                      <span>filter_alpha (+4 bar) / 避坑率</span>
                    </Tooltip>
                  }
                  value={`${formatRatioPct(summary?.filter_alpha_4, 3)} / ${formatRatioPct(summary?.dodged_loss_rate_4)}`}
                />
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  +1/+12 bar Alpha：{formatRatioPct(summary?.filter_alpha_1, 3)} /{' '}
                  {formatRatioPct(summary?.filter_alpha_12, 3)}
                </Typography.Text>
              </Card>
            </Col>
          </Row>

          <Divider style={{ margin: '8px 0' }} />

          <Table<LiveAttributionGroup>
            rowKey={(r) => `${r.prompt_hash}-${r.provider_id}`}
            size="small"
            loading={attrLoading}
            columns={groupColumns}
            dataSource={attrData?.by_group || []}
            pagination={false}
            locale={{ emptyText: <Empty description="暂无分组归因数据（待交易关联或历史回放累计）" /> }}
          />
        </Space>
      </Card>

      {/* 下半区：离线 A/B 对照回放测评 */}
      <Card
        title="离线 A/B 对照回放测评（零未来数据泄漏 · 仅使用冻结快照）"
        extra={
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void loadRuns()} loading={runsLoading}>
              刷新列表
            </Button>
            <Button type="primary" icon={<ExperimentOutlined />} onClick={openCreateModal}>
              发起 A/B 回放测评
            </Button>
          </Space>
        }
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="Colab GPU 实盘优先隔离保护"
            description="离线回放仅输入实盘 K 线时刻冻结的 input_snapshot，默认串行 (concurrency=1) 执行并受 eval_min_delay_secs 节流，在检测到实盘推理请求排队时自动让出 GPU 算力。"
          />

          <Table<EvalRunOut>
            rowKey={(r) => String(r.id)}
            loading={runsLoading}
            columns={runColumns}
            dataSource={runs}
            pagination={{ pageSize: 10 }}
            locale={{
              emptyText: (
                <Empty description="尚未发起任何离线 A/B 对照回放任务，点击右上角「发起 A/B 回放测评」开始对比" />
              ),
            }}
          />
        </Space>
      </Card>

      <Modal
        title="发起离线 A/B 对照回放测评"
        open={createOpen}
        width={700}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void handleCreateRun()}
        confirmLoading={creating}
        okText="提交回放任务"
        destroyOnClose
      >
        <Form<EvalRunCreatePayload> form={runForm} layout="vertical">
          <Form.Item
            label="测评任务名称"
            name="name"
            rules={[{ required: true, message: '请输入任务名称' }]}
          >
            <Input placeholder="例如：Qwen4 提示词 v1 vs v2 成本压力回放" />
          </Form.Item>

          <Row gutter={16}>
            <Col span={12}>
              <Form.Item
                label="Arm A Provider（基线）"
                name="arm_a_provider_id"
                rules={[{ required: true, message: '请选择 Arm A Provider' }]}
              >
                <Select
                  options={providers.map((p) => ({
                    label: `${p.name} (${p.role_slot})`,
                    value: p.id,
                  }))}
                />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item
                label="Arm A Prompt（基线）"
                name="arm_a_prompt_id"
                rules={[{ required: true, message: '请选择 Arm A Prompt' }]}
              >
                <Select
                  options={prompts.map((p) => ({
                    label: `${p.profile} ${formatVersion(p.version)} (${shortHash(p.prompt_hash)})`,
                    value: p.id,
                  }))}
                />
              </Form.Item>
            </Col>
          </Row>

          <Row gutter={16}>
            <Col span={12}>
              <Form.Item label="Arm B Provider（对照，可选）" name="arm_b_provider_id">
                <Select
                  allowClear
                  placeholder="留空则仅测 Arm A"
                  options={providers.map((p) => ({
                    label: `${p.name} (${p.role_slot})`,
                    value: p.id,
                  }))}
                />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item label="Arm B Prompt（对照，可选）" name="arm_b_prompt_id">
                <Select
                  allowClear
                  placeholder="选择对比提示词版本"
                  options={prompts.map((p) => ({
                    label: `${p.profile} ${formatVersion(p.version)} (${shortHash(p.prompt_hash)})`,
                    value: p.id,
                  }))}
                />
              </Form.Item>
            </Col>
          </Row>

          <Row gutter={16}>
            <Col span={12}>
              <Form.Item label="限定交易对 (pair，可选)" name="pair">
                <Input placeholder="留空回放全部交易对，如 BTC/USDT:USDT" />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item label="最大回放样本数 (limit)" name="limit">
                <InputNumber min={1} max={2000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>

          <Row gutter={16}>
            <Col span={8}>
              <Form.Item
                label="手续费压力倍率"
                name="fee_stress_multiplier"
                tooltip="默认 1.5x，验证策略在更高滑点与 Taker 手续费下仍保持正收益"
                rules={[{ required: true }]}
              >
                <InputNumber min={1} max={5} step={0.1} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item
                label="最小晋级样本数 (min_samples)"
                name="min_samples"
                rules={[{ required: true }]}
              >
                <InputNumber min={1} max={2000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item
                label="最大 JSON 错误率门槛"
                name="max_json_error_rate"
                tooltip="例如 0.05 表示 JSON 解析错误率必须 <= 5% 才能晋级"
                rules={[{ required: true }]}
              >
                <InputNumber min={0} max={1} step={0.01} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
        </Form>
      </Modal>

      <Drawer
        title={`测评任务详情：${activeRun?.name || ''}`}
        width={920}
        open={samplesDrawerOpen}
        onClose={() => setSamplesDrawerOpen(false)}
      >
        {activeRun && (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Descriptions bordered size="small" column={2}>
              <Descriptions.Item label="状态">
                <Tag color={evalStatusMeta(activeRun.status).color}>
                  {evalStatusMeta(activeRun.status).label}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="完成样本">
                {activeRun.completed_samples} / {activeRun.total_samples}
              </Descriptions.Item>
              <Descriptions.Item label="门槛判定">
                {activeRun.passed_gates === true
                  ? '通过晋级门槛'
                  : activeRun.passed_gates === false
                    ? '未通过晋级门槛'
                    : '待定'}
              </Descriptions.Item>
              <Descriptions.Item label="结束时间">
                {formatDateTime(activeRun.finished_at)}
              </Descriptions.Item>
            </Descriptions>

            {activeRun.gate_reasons && activeRun.gate_reasons.length > 0 && (
              <Alert
                type={activeRun.passed_gates ? 'success' : 'warning'}
                showIcon
                message="门槛检查明细 (gate_reasons)"
                description={activeRun.gate_reasons.join('；')}
              />
            )}

            {activeRun.summary_metrics && Object.keys(activeRun.summary_metrics).length > 0 && (
              <Card size="small" title="汇总指标对比 (summary_metrics)">
                <pre className="llm-pre-block">{safeJsonStringify(activeRun.summary_metrics)}</pre>
              </Card>
            )}

            <Card
              size="small"
              title="样本逐条回放明细"
              extra={
                resolveWinnerPromptId(activeRun) !== null ? (
                  <Popconfirm
                    title="确认热激活胜出提示词？"
                    onConfirm={() => {
                      const id = resolveWinnerPromptId(activeRun);
                      if (id !== null) {
                        void handleActivateWinnerPrompt(id);
                      }
                    }}
                  >
                    <Button size="small" type="primary" icon={<PlusOutlined />}>
                      激活胜出提示词
                    </Button>
                  </Popconfirm>
                ) : null
              }
            >
              <Table<EvalSampleOut>
                rowKey={(s) => String(s.id)}
                size="small"
                loading={samplesLoading}
                columns={sampleColumns}
                dataSource={samples}
                pagination={{
                  current: samplesPage,
                  pageSize: 100,
                  total: samplesTotal,
                  onChange: (p) => void openSamplesDrawer(activeRun, p),
                }}
                locale={{ emptyText: <Empty description="暂无样本明细" /> }}
              />
            </Card>
          </Space>
        )}
      </Drawer>
    </Space>
  );
};
