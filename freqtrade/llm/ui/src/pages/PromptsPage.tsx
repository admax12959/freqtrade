import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircleOutlined,
  DiffOutlined,
  ExperimentOutlined,
  PlusOutlined,
  ReloadOutlined,
  SaveOutlined,
} from '@ant-design/icons';
import {
  Alert,
  App,
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { llmApi } from '../api/client';
import type {
  EntityId,
  LlmLogSummary,
  PromptCreatePayload,
  PromptDiffResult,
  PromptPreviewResult,
  PromptVersionOut,
  ProviderOut,
} from '../api/types';
import { formatDateTime, formatVersion, safeJsonStringify, shortHash } from '../utils/format';

const SUGGESTED_VARS = [
  'pair',
  'timeframe',
  'candle_ts',
  'close',
  'open',
  'high',
  'low',
  'volume',
  'price_change_pct_1',
  'price_change_pct_4',
  'price_change_pct_12',
  'rsi',
  'ema_fast',
  'ema_slow',
  'ema_trend',
  'atr',
  'atr_pct',
  'bb_width',
  'adx',
  'funding_rate',
  'mark_price',
  'open_interest_change_pct',
  'candidate_side',
  'position_side',
  'position_leverage',
  'unrealized_pnl_pct',
  'recent_candles_summary',
  'market_note',
];

const DiffLinesView: React.FC<{ diffText: string }> = ({ diffText }) => {
  if (!diffText.trim()) {
    return <Typography.Text type="secondary">（两个版本在此模板上完全一致）</Typography.Text>;
  }
  const lines = diffText.split('\n');
  return (
    <pre className="llm-pre-block">
      {lines.map((line, idx) => {
        let color: string | undefined;
        let bg: string | undefined;
        if (line.startsWith('+') && !line.startsWith('+++')) {
          color = '#237804';
          bg = '#f6ffed';
        } else if (line.startsWith('-') && !line.startsWith('---')) {
          color = '#cf1322';
          bg = '#fff1f0';
        } else if (line.startsWith('@@')) {
          color = '#0958d9';
          bg = '#e6f4ff';
        }
        return (
          <div key={idx} style={{ color, backgroundColor: bg, padding: '0 4px' }}>
            {line || ' '}
          </div>
        );
      })}
    </pre>
  );
};

export const PromptsPage: React.FC = () => {
  const { message } = App.useApp();
  const [form] = Form.useForm<PromptCreatePayload>();

  const [prompts, setPrompts] = useState<PromptVersionOut[]>([]);
  const [providers, setProviders] = useState<ProviderOut[]>([]);
  const [recentTraces, setRecentTraces] = useState<LlmLogSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedProfile, setSelectedProfile] = useState<string>('ALL');
  const [selectedPromptId, setSelectedPromptId] = useState<EntityId | null>(null);

  const [saving, setSaving] = useState(false);
  const saveLockRef = useRef(false);
  const initializedRef = useRef(false);

  // Diff modal state
  const [diffOpen, setDiffOpen] = useState(false);
  const [diffBaseId, setDiffBaseId] = useState<EntityId | null>(null);
  const [diffTargetId, setDiffTargetId] = useState<EntityId | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffResult, setDiffResult] = useState<PromptDiffResult | null>(null);

  // Preview / dry-run drawer state
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewTraceId, setPreviewTraceId] = useState<string | undefined>(undefined);
  const [previewSampleJson, setPreviewSampleJson] = useState<string>('');
  const [runRealAi, setRunRealAi] = useState(false);
  const [previewProviderId, setPreviewProviderId] = useState<EntityId | undefined>(undefined);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewResult, setPreviewResult] = useState<PromptPreviewResult | null>(null);

  const loadPrompts = useCallback(async () => {
    setLoading(true);
    try {
      const data = await llmApi.listPrompts();
      const list = data.prompts || [];
      setPrompts(list);
      if (list.length > 0 && !initializedRef.current) {
        initializedRef.current = true;
        const active = list.find((p) => p.is_active) || list[0];
        setSelectedPromptId(active.id);
        form.setFieldsValue({
          profile: active.profile,
          system_template: active.system_template,
          user_template: active.user_template,
          required_vars: active.required_vars,
          temperature: active.temperature,
          max_tokens: active.max_tokens,
          allow_thinking: active.allow_thinking,
          output_schema_version: active.output_schema_version,
        });
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载 Prompt 版本列表失败');
    } finally {
      setLoading(false);
    }
  }, [form, message]);

  useEffect(() => {
    void loadPrompts();
  }, [loadPrompts]);

  const loadAuxForPreview = async () => {
    try {
      const [provRes, logsRes] = await Promise.all([
        llmApi.listProviders(),
        llmApi.listLogs({ limit: 20, offset: 0 }),
      ]);
      const provList = provRes.providers || [];
      setProviders(provList);
      setRecentTraces(logsRes.items || []);
      if (!previewProviderId && provList.length > 0) {
        const activeProv = provList.find((p) => p.is_active) || provList[0];
        setPreviewProviderId(activeProv.id);
      }
    } catch {
      // Non-fatal; user can still preview with sample vars
    }
  };

  const profiles = useMemo(() => {
    const set = new Set<string>();
    prompts.forEach((p) => set.add(p.profile));
    return Array.from(set);
  }, [prompts]);

  const filteredPrompts = useMemo(() => {
    if (selectedProfile === 'ALL') {
      return prompts;
    }
    return prompts.filter((p) => p.profile === selectedProfile);
  }, [prompts, selectedProfile]);

  const handleSelectPromptToEditor = (record: PromptVersionOut) => {
    setSelectedPromptId(record.id);
    form.setFieldsValue({
      profile: record.profile,
      system_template: record.system_template,
      user_template: record.user_template,
      required_vars: record.required_vars,
      temperature: record.temperature,
      max_tokens: record.max_tokens,
      allow_thinking: record.allow_thinking,
      output_schema_version: record.output_schema_version,
    });
    message.info(`已将 ${record.profile} ${formatVersion(record.version)} 载入右侧编辑器`);
  };

  const handleResetNewVersion = () => {
    setSelectedPromptId(null);
    form.setFieldsValue({
      profile: profiles[0] || 'binance_perps_v1',
      system_template: '',
      user_template: '',
      required_vars: ['pair', 'timeframe', 'candle_ts'],
      temperature: 0.1,
      max_tokens: 1024,
      allow_thinking: false,
      output_schema_version: 'v1',
    });
  };

  const handleSaveNewVersion = async () => {
    if (saveLockRef.current) {
      return;
    }
    let values: PromptCreatePayload;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }

    saveLockRef.current = true;
    setSaving(true);
    try {
      const created = await llmApi.createPrompt({
        ...values,
        profile: values.profile.trim(),
        required_vars: values.required_vars || [],
      });
      message.success(
        `已创建不可变新版本：${created.profile} ${formatVersion(created.version)} (${shortHash(created.prompt_hash)})`,
      );
      setSelectedPromptId(created.id);
      await loadPrompts();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '创建 Prompt 版本失败');
    } finally {
      saveLockRef.current = false;
      setSaving(false);
    }
  };

  const handleActivate = async (record: PromptVersionOut) => {
    try {
      await llmApi.activatePrompt(record.id);
      message.success(`已热激活 ${record.profile} ${formatVersion(record.version)}`);
      await loadPrompts();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '热激活 Prompt 失败');
    }
  };

  const openDiffModal = (record: PromptVersionOut) => {
    setDiffBaseId(record.id);
    const other = prompts.find((p) => p.id !== record.id) || null;
    setDiffTargetId(other ? other.id : null);
    setDiffResult(null);
    setDiffOpen(true);
    if (other) {
      void fetchDiff(record.id, other.id);
    }
  };

  const fetchDiff = async (fromId: EntityId, againstId: EntityId) => {
    setDiffLoading(true);
    try {
      const res = await llmApi.diffPrompt(fromId, againstId);
      setDiffResult(res);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '获取版本 Diff 失败');
    } finally {
      setDiffLoading(false);
    }
  };

  const openPreviewDrawer = () => {
    setPreviewResult(null);
    setPreviewOpen(true);
    void loadAuxForPreview();
  };

  const handleRunPreview = async () => {
    let values: PromptCreatePayload;
    try {
      values = await form.validateFields(['system_template', 'user_template', 'required_vars']);
    } catch {
      message.warning('请先在编辑器中填写 System Prompt 与 User Prompt 模板');
      return;
    }

    let parsedSampleVars: Record<string, unknown> | null = null;
    if (previewSampleJson.trim()) {
      try {
        parsedSampleVars = JSON.parse(previewSampleJson) as Record<string, unknown>;
      } catch {
        message.error('自定义 sample_vars 不是合法 JSON，请检查格式');
        return;
      }
    }

    setPreviewLoading(true);
    try {
      const res = await llmApi.previewPrompt({
        system_template: values.system_template,
        user_template: values.user_template,
        required_vars: values.required_vars || [],
        source_trace_id: previewTraceId || null,
        sample_vars: parsedSampleVars,
        run_real_ai: runRealAi,
        provider_id: runRealAi ? previewProviderId || null : null,
      });
      setPreviewResult(res);
      if (runRealAi) {
        message.success('已完成模板渲染并执行不下单 AI 试跑');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '预览或试跑失败');
    } finally {
      setPreviewLoading(false);
    }
  };

  const columns: ColumnsType<PromptVersionOut> = [
    {
      title: 'Profile 与版本',
      key: 'version',
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          <Space>
            <Badge
              status={record.is_active ? 'processing' : 'default'}
              text={
                <Typography.Text strong>
                  {record.profile} · {formatVersion(record.version)}
                </Typography.Text>
              }
            />
            {record.is_active && <Tag color="green">当前激活</Tag>}
          </Space>
          <Space size={6}>
            <Tag color="blue">
              <Typography.Text copyable={{ text: record.prompt_hash }} style={{ fontSize: 12 }}>
                {shortHash(record.prompt_hash)}
              </Typography.Text>
            </Tag>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {formatDateTime(record.created_at)}
            </Typography.Text>
          </Space>
        </Space>
      ),
    },
    {
      title: '参数',
      key: 'params',
      width: 140,
      render: (_, record) => (
        <Space direction="vertical" size={0} style={{ fontSize: 12 }}>
          <span>T={record.temperature} · {record.max_tokens} tok</span>
          <span>思考链：{record.allow_thinking ? '允许' : '关闭'}</span>
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 185,
      render: (_, record) => (
        <Space size={4} wrap>
          <Button size="small" onClick={() => handleSelectPromptToEditor(record)}>
            载入
          </Button>
          <Button size="small" icon={<DiffOutlined />} onClick={() => openDiffModal(record)}>
            Diff
          </Button>
          {!record.is_active && (
            <Popconfirm
              title={`确认热激活 ${record.profile} ${formatVersion(record.version)}？`}
              description="实盘推理将立即切换为此版本，不影响历史成交归因。"
              onConfirm={() => void handleActivate(record)}
            >
              <Button size="small" type="primary" ghost icon={<CheckCircleOutlined />}>
                激活
              </Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Alert
        type="info"
        showIcon
        message="不可变版本管理与 Jinja2 沙箱校验"
        description="所有提示词版本均为不可变记录：每次保存会计算新的 prompt_hash 并递增版本号，绝不覆盖历史版本；保存时后端会自动用 Jinja2 SandboxedEnvironment (StrictUndefined) 校验变量白名单。"
      />

      <Row gutter={16} align="top">
        <Col xs={24} lg={10}>
          <Card
            title="历史提示词版本"
            extra={
              <Space>
                <Select
                  size="small"
                  style={{ width: 150 }}
                  value={selectedProfile}
                  onChange={setSelectedProfile}
                  options={[
                    { label: '全部 Profile', value: 'ALL' },
                    ...profiles.map((p) => ({ label: p, value: p })),
                  ]}
                />
                <Button size="small" icon={<ReloadOutlined />} onClick={() => void loadPrompts()} loading={loading}>
                  刷新
                </Button>
              </Space>
            }
          >
            <Table<PromptVersionOut>
              rowKey={(r) => String(r.id)}
              size="small"
              loading={loading}
              columns={columns}
              dataSource={filteredPrompts}
              pagination={{ pageSize: 8, size: 'small' }}
              rowClassName={(r) => (r.id === selectedPromptId ? 'ant-table-row-selected' : '')}
              locale={{ emptyText: <Empty description="暂无提示词版本" /> }}
            />
          </Card>
        </Col>

        <Col xs={24} lg={14}>
          <Card
            title="新建提示词版本编辑器（保存即生成新版本）"
            extra={
              <Space>
                <Button icon={<PlusOutlined />} onClick={handleResetNewVersion}>
                  清空新建
                </Button>
                <Button icon={<ExperimentOutlined />} onClick={openPreviewDrawer}>
                  预览与不下单试跑
                </Button>
                <Button
                  type="primary"
                  icon={<SaveOutlined />}
                  loading={saving}
                  onClick={() => void handleSaveNewVersion()}
                >
                  保存为新版本
                </Button>
              </Space>
            }
          >
            <Form<PromptCreatePayload> form={form} layout="vertical">
              <Row gutter={16}>
                <Col span={12}>
                  <Form.Item
                    label="Profile 分组名称"
                    name="profile"
                    tooltip="同策略系列的提示词共享同一 Profile（如 binance_perps_v1）"
                    rules={[{ required: true, message: '请输入 profile 名称' }]}
                  >
                    <Input placeholder="binance_perps_v1" />
                  </Form.Item>
                </Col>
                <Col span={12}>
                  <Form.Item
                    label="输出 JSON Schema 版本"
                    name="output_schema_version"
                    initialValue="v1"
                  >
                    <Input placeholder="v1" />
                  </Form.Item>
                </Col>
              </Row>

              <Form.Item
                label="必须注入变量 (required_vars)"
                name="required_vars"
                tooltip="模板中声明使用的行情/持仓上下文变量，StrictUndefined 模式下未提供将阻断保存或试跑预警"
              >
                <Select
                  mode="tags"
                  placeholder="输入或选择允许的模板变量"
                  options={SUGGESTED_VARS.map((v) => ({ label: v, value: v }))}
                />
              </Form.Item>

              <Row gutter={16}>
                <Col span={8}>
                  <Form.Item
                    label="采样温度 (temperature)"
                    name="temperature"
                    rules={[{ required: true }]}
                  >
                    <InputNumber min={0} max={2} step={0.05} style={{ width: '100%' }} />
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item
                    label="最大生成 Token (max_tokens)"
                    name="max_tokens"
                    rules={[{ required: true }]}
                  >
                    <InputNumber min={32} max={8192} step={128} style={{ width: '100%' }} />
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item
                    label="允许 <think> 推理链"
                    name="allow_thinking"
                    valuePropName="checked"
                    tooltip="开启时允许 Qwen 输出 <think>...</think>，后端会自动剥离后再解析 JSON"
                  >
                    <Switch checkedChildren="允许" unCheckedChildren="禁止" />
                  </Form.Item>
                </Col>
              </Row>

              <Form.Item
                label="System Prompt 模板 (system_template)"
                name="system_template"
                rules={[{ required: true, message: '请输入 System Prompt 模板' }]}
              >
                <Input.TextArea
                  rows={8}
                  placeholder="定义角色定位、Mission 与 Never 硬边界规则，以及输出 JSON Schema 约束..."
                />
              </Form.Item>

              <Form.Item
                label="User Prompt 模板 (user_template)"
                name="user_template"
                rules={[{ required: true, message: '请输入 User Prompt 模板' }]}
              >
                <Input.TextArea
                  rows={8}
                  placeholder="使用 Jinja2 变量占位符，例如 {{ pair }}、{{ timeframe }}、{{ close }}、{{ recent_candles_summary }}..."
                />
              </Form.Item>
            </Form>
          </Card>
        </Col>
      </Row>

      <Modal
        title="提示词版本 Diff 对比"
        open={diffOpen}
        width={880}
        onCancel={() => setDiffOpen(false)}
        footer={[
          <Button key="close" onClick={() => setDiffOpen(false)}>
            关闭
          </Button>,
        ]}
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Space wrap>
            <Typography.Text strong>基准版本：</Typography.Text>
            <Select
              style={{ width: 260 }}
              value={diffBaseId ?? undefined}
              onChange={(val) => {
                setDiffBaseId(val);
                if (diffTargetId !== null) {
                  void fetchDiff(val, diffTargetId);
                }
              }}
              options={prompts.map((p) => ({
                label: `${p.profile} ${formatVersion(p.version)} (${shortHash(p.prompt_hash)})`,
                value: p.id,
              }))}
            />
            <Typography.Text strong>对比目标版本 (against)：</Typography.Text>
            <Select
              style={{ width: 260 }}
              value={diffTargetId ?? undefined}
              onChange={(val) => {
                setDiffTargetId(val);
                if (diffBaseId !== null) {
                  void fetchDiff(diffBaseId, val);
                }
              }}
              options={prompts.map((p) => ({
                label: `${p.profile} ${formatVersion(p.version)} (${shortHash(p.prompt_hash)})`,
                value: p.id,
              }))}
            />
          </Space>

          {diffLoading ? (
            <Alert type="info" message="正在计算版本差异..." />
          ) : diffResult ? (
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              <Card size="small" title="System Prompt Diff">
                <DiffLinesView diffText={diffResult.system_diff} />
              </Card>
              <Card size="small" title="User Prompt Diff">
                <DiffLinesView diffText={diffResult.user_diff} />
              </Card>
            </Space>
          ) : (
            <Empty description="请选择两个版本进行对比" />
          )}
        </Space>
      </Modal>

      <Drawer
        title="提示词渲染预览与不下单试跑"
        width={760}
        open={previewOpen}
        onClose={() => setPreviewOpen(false)}
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="安全试跑保证"
            description="本试跑仅渲染当前编辑框中的 Prompt 并可选调用指定 Provider 验证 JSON 解析效果，绝不会生成任何实盘或 Dry-Run 订单。"
          />

          <Form layout="vertical">
            <Form.Item
              label="从历史请求快照加载变量 (source_trace_id，可选)"
              tooltip="选择一条真实记录的输入快照来填充 Jinja2 变量"
            >
              <Select
                allowClear
                showSearch
                placeholder="选择历史 Trace ID（留空则使用默认样例或下方 JSON）"
                value={previewTraceId}
                onChange={(v) => setPreviewTraceId(v)}
                options={recentTraces.map((t) => ({
                  label: `${t.pair} · ${formatDateTime(t.ts_utc)} · ${shortHash(t.trace_id, 10)}`,
                  value: t.trace_id,
                }))}
              />
            </Form.Item>

            <Form.Item label="自定义样例变量覆盖 (sample_vars JSON，可选)">
              <Input.TextArea
                rows={3}
                value={previewSampleJson}
                onChange={(e) => setPreviewSampleJson(e.target.value)}
                placeholder='例如：{"pair": "BTC/USDT:USDT", "timeframe": "5m", "close": 98500}'
              />
            </Form.Item>

            <Row gutter={16}>
              <Col span={10}>
                <Form.Item label="调用真实 AI 试跑 (run_real_ai)">
                  <Switch
                    checked={runRealAi}
                    onChange={setRunRealAi}
                    checkedChildren="真实调用"
                    unCheckedChildren="仅本地渲染"
                  />
                </Form.Item>
              </Col>
              {runRealAi && (
                <Col span={14}>
                  <Form.Item label="选择测试 Provider">
                    <Select
                      value={previewProviderId}
                      onChange={setPreviewProviderId}
                      options={providers.map((p) => ({
                        label: `${p.name} (${p.model})${p.is_active ? ' [当前]' : ''}`,
                        value: p.id,
                      }))}
                    />
                  </Form.Item>
                </Col>
              )}
            </Row>

            <Button type="primary" loading={previewLoading} onClick={() => void handleRunPreview()} block>
              {runRealAi ? '渲染并执行 AI 试跑（不下单）' : '仅渲染 Prompt 并估算 Token'}
            </Button>
          </Form>

          {previewResult && (
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              {previewResult.missing_vars.length > 0 && (
                <Alert
                  type="warning"
                  showIcon
                  message="检测到缺失模板变量 (missing_vars)"
                  description={`缺失变量：${previewResult.missing_vars.join(', ')}`}
                />
              )}

              <Descriptions bordered size="small" column={2}>
                <Descriptions.Item label="预估输入 Token">
                  <Tag color="blue">{previewResult.estimated_tokens} tokens</Tag>
                </Descriptions.Item>
                <Descriptions.Item label="缺失变量数">
                  {previewResult.missing_vars.length === 0 ? (
                    <Tag color="green">0（变量完整）</Tag>
                  ) : (
                    <Tag color="orange">{previewResult.missing_vars.length}</Tag>
                  )}
                </Descriptions.Item>
              </Descriptions>

              <Card size="small" title="渲染结果：System Prompt">
                <pre className="llm-pre-block">{previewResult.rendered_system || '（空）'}</pre>
              </Card>

              <Card size="small" title="渲染结果：User Prompt">
                <pre className="llm-pre-block">{previewResult.rendered_user || '（空）'}</pre>
              </Card>

              {previewResult.ai_result && (
                <Card size="small" title="AI 试跑返回结果 (ai_result)">
                  <pre className="llm-pre-block">{safeJsonStringify(previewResult.ai_result)}</pre>
                </Card>
              )}
            </Space>
          )}
        </Space>
      </Drawer>
    </Space>
  );
};
