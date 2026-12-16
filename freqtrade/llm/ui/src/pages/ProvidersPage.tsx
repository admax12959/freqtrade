import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiOutlined,
  CheckCircleOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  App,
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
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
  Tooltip,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { llmApi } from '../api/client';
import type {
  EntityId,
  ProviderOut,
  ProviderTestResult,
  ProviderUpsertPayload,
} from '../api/types';
import { formatDateTime, formatMs } from '../utils/format';

interface ProviderFormValues extends ProviderUpsertPayload {
  clear_api_key?: boolean;
}

const ROLE_SLOT_OPTIONS = [
  { label: '快速主推理 (fast)', value: 'fast' },
  { label: '深度推理 (reasoning)', value: 'reasoning' },
  { label: '离线测评专用 (eval)', value: 'eval' },
];

const RESPONSE_FORMAT_OPTIONS = [
  { label: 'json_object（通用 JSON 模式，推荐 llama.cpp）', value: 'json_object' },
  { label: 'json_schema（严格 JSON Schema 约束）', value: 'json_schema' },
  { label: 'none（仅依赖 Prompt 约束 JSON）', value: 'none' },
];

export const ProvidersPage: React.FC = () => {
  const { message } = App.useApp();
  const [form] = Form.useForm<ProviderFormValues>();

  const [providers, setProviders] = useState<ProviderOut[]>([]);
  const [loading, setLoading] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ProviderOut | null>(null);
  const [saving, setSaving] = useState(false);
  const saveLockRef = useRef(false);

  const [testingId, setTestingId] = useState<EntityId | null>(null);
  const [testResult, setTestResult] = useState<{
    provider: ProviderOut;
    result: ProviderTestResult;
  } | null>(null);

  const clearApiKey = Form.useWatch('clear_api_key', form);

  const loadProviders = useCallback(async () => {
    setLoading(true);
    try {
      const data = await llmApi.listProviders();
      setProviders(data.providers || []);
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载 Provider 列表失败');
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadProviders();
  }, [loadProviders]);

  const openCreateModal = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({
      role_slot: 'fast',
      response_format_mode: 'json_object',
      send_chat_template_kwargs: false,
      timeout_connect_s: 5,
      timeout_read_s: 45,
      max_tokens: 1024,
      rpm_limit: 60,
      daily_token_limit: 2000000,
      clear_api_key: false,
    });
    setModalOpen(true);
  };

  const openEditModal = (record: ProviderOut) => {
    setEditing(record);
    form.resetFields();
    form.setFieldsValue({
      name: record.name,
      base_url: record.base_url,
      model: record.model,
      role_slot: record.role_slot,
      api_key: '',
      clear_api_key: false,
      response_format_mode: record.response_format_mode,
      send_chat_template_kwargs: record.send_chat_template_kwargs,
      timeout_connect_s: record.timeout_connect_s,
      timeout_read_s: record.timeout_read_s,
      max_tokens: record.max_tokens,
      rpm_limit: record.rpm_limit,
      daily_token_limit: record.daily_token_limit,
    });
    setModalOpen(true);
  };

  const applyColabPreset = () => {
    form.setFieldsValue({
      name: form.getFieldValue('name') || 'Colab llama.cpp (8001)',
      base_url: 'http://127.0.0.1:8001/v1',
      model: 'himalaya-qwen4-35b-a3b-uncensored',
      role_slot: 'fast',
      api_key: '',
      clear_api_key: editing?.has_api_key ? true : false,
      response_format_mode: 'json_object',
      send_chat_template_kwargs: false,
      timeout_connect_s: 5,
      timeout_read_s: 45,
      max_tokens: 1024,
      rpm_limit: 60,
      daily_token_limit: 2000000,
    });
    message.success('已一键填入 Colab llama.cpp (8001) 本地 Qwen 4 参数');
  };

  const handleSave = async () => {
    if (saveLockRef.current) {
      return;
    }
    let values: ProviderFormValues;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }

    saveLockRef.current = true;
    setSaving(true);
    try {
      const payload: ProviderUpsertPayload = {
        name: values.name.trim(),
        base_url: values.base_url.trim(),
        model: values.model.trim(),
        role_slot: values.role_slot,
        response_format_mode: values.response_format_mode,
        send_chat_template_kwargs: Boolean(values.send_chat_template_kwargs),
        timeout_connect_s: values.timeout_connect_s,
        timeout_read_s: values.timeout_read_s,
        max_tokens: values.max_tokens,
        rpm_limit: values.rpm_limit,
        daily_token_limit: values.daily_token_limit,
      };

      const trimmedKey = values.api_key?.trim() ?? '';
      if (editing) {
        if (values.clear_api_key) {
          payload.api_key = '';
        } else if (trimmedKey.length > 0) {
          payload.api_key = trimmedKey;
        }
        await llmApi.updateProvider(editing.id, payload);
        message.success('Provider 配置已更新');
      } else {
        payload.api_key = trimmedKey;
        await llmApi.createProvider(payload);
        message.success('新 Provider 已创建');
      }
      setModalOpen(false);
      await loadProviders();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存 Provider 失败');
    } finally {
      saveLockRef.current = false;
      setSaving(false);
    }
  };

  const handleActivate = async (record: ProviderOut) => {
    try {
      await llmApi.activateProvider(record.id);
      message.success(`已激活 Provider「${record.name}」并重置熔断器`);
      await loadProviders();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '激活 Provider 失败');
    }
  };

  const handleDelete = async (record: ProviderOut) => {
    try {
      await llmApi.deleteProvider(record.id);
      message.success(`已删除 Provider「${record.name}」`);
      if (testResult?.provider.id === record.id) {
        setTestResult(null);
      }
      await loadProviders();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除 Provider 失败');
    }
  };

  const handleTest = async (record: ProviderOut) => {
    setTestingId(record.id);
    try {
      const result = await llmApi.testProvider(record.id);
      setTestResult({ provider: record, result });
      if (result.ok) {
        message.success(`探活成功：${record.name} (${formatMs(result.latency_ms)})`);
      } else {
        message.warning(`探活异常：${result.message}`);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '连通性测试请求失败');
    } finally {
      setTestingId(null);
    }
  };

  const columns: ColumnsType<ProviderOut> = [
    {
      title: '名称与状态',
      key: 'name',
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          <Space>
            <Badge
              status={record.is_active ? 'processing' : 'default'}
              text={<Typography.Text strong>{record.name}</Typography.Text>}
            />
            {record.is_active && <Tag color="green">当前运行中</Tag>}
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            ID: {record.id} · 更新于 {formatDateTime(record.updated_at)}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '角色槽位',
      dataIndex: 'role_slot',
      width: 120,
      render: (slot: string) => <Tag color="blue">{slot}</Tag>,
    },
    {
      title: 'Base URL 与模型',
      key: 'endpoint',
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          <Typography.Text code copyable={{ text: record.base_url }}>
            {record.base_url}
          </Typography.Text>
          <Typography.Text type="secondary">模型：{record.model}</Typography.Text>
        </Space>
      ),
    },
    {
      title: 'API Key 状态',
      key: 'api_key',
      width: 170,
      render: (_, record) =>
        record.has_api_key ? (
          <Tag color="geekblue">{record.api_key_masked || '已加密存储'}</Tag>
        ) : (
          <Tag>无密码（本地免密）</Tag>
        ),
    },
    {
      title: '并发与安全限制',
      key: 'limits',
      width: 220,
      render: (_, record) => (
        <Space direction="vertical" size={0} style={{ fontSize: 12 }}>
          <span>
            JSON 模式：<Tag>{record.response_format_mode}</Tag>
          </span>
          <span>
            超时：{record.timeout_connect_s}s / {record.timeout_read_s}s · 上限 {record.max_tokens} Token
          </span>
          <span>
            限流：{record.rpm_limit} RPM · 日额 {record.daily_token_limit.toLocaleString('zh-CN')}
          </span>
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 280,
      render: (_, record) => (
        <Space wrap size="small">
          <Button
            size="small"
            icon={<ApiOutlined />}
            loading={testingId === record.id}
            onClick={() => void handleTest(record)}
          >
            测试连通
          </Button>
          {!record.is_active && (
            <Popconfirm
              title={`确认热切换到「${record.name}」？`}
              description="将立即切换实盘推理使用的 Provider 并重置熔断器。"
              onConfirm={() => void handleActivate(record)}
            >
              <Button size="small" type="primary" ghost icon={<CheckCircleOutlined />}>
                设为当前
              </Button>
            </Popconfirm>
          )}
          <Button size="small" icon={<EditOutlined />} onClick={() => openEditModal(record)}>
            编辑
          </Button>
          <Tooltip title={record.is_active ? '当前正在使用的 Provider 不能直接删除' : '删除此 Provider'}>
            <Popconfirm
              title={`确认删除「${record.name}」？`}
              description="删除后无法恢复，历史日志仍会保留其 ID 引用。"
              disabled={record.is_active}
              onConfirm={() => void handleDelete(record)}
            >
              <Button size="small" danger icon={<DeleteOutlined />} disabled={record.is_active}>
                删除
              </Button>
            </Popconfirm>
          </Tooltip>
        </Space>
      ),
    },
  ];

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Alert
        type="info"
        showIcon
        message="Provider 安全与本地适配说明"
        description="API Key 使用 Fernet 对称加密存储在本地 SQLite 中，列表接口仅返回脱敏掩码。Base URL 需符合 config.json 中 llm.allowed_url_patterns 白名单且经过 SSRF / DNS-Rebinding 校验；支持无密码本地服务（如 8001 端口 Colab llama.cpp）。"
      />

      {testResult && (
        <Alert
          type={testResult.result.ok ? 'success' : 'error'}
          showIcon
          closable
          onClose={() => setTestResult(null)}
          message={`连通性测试结果 — ${testResult.provider.name}：${testResult.result.ok ? '连接正常' : '连接失败'}`}
          description={
            <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3 }} style={{ marginTop: 8 }}>
              <Descriptions.Item label="HTTP 状态">
                {testResult.result.http_status ?? '无响应'}
              </Descriptions.Item>
              <Descriptions.Item label="往返耗时">
                {formatMs(testResult.result.latency_ms)}
              </Descriptions.Item>
              <Descriptions.Item label="JSON 输出能力">
                {testResult.result.json_supported ? (
                  <Tag color="green">支持 JSON</Tag>
                ) : (
                  <Tag color="orange">未确认 / 需降级解析</Tag>
                )}
              </Descriptions.Item>
              <Descriptions.Item label="返回模型">{testResult.result.model || '-'}</Descriptions.Item>
              <Descriptions.Item label="错误码">
                {testResult.result.error_class || '无'}
              </Descriptions.Item>
              <Descriptions.Item label="中文诊断信息">
                {testResult.result.message}
              </Descriptions.Item>
            </Descriptions>
          }
        />
      )}

      <Card
        title="LLM Provider 节点列表"
        extra={
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void loadProviders()} loading={loading}>
              刷新
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreateModal}>
              新增 Provider
            </Button>
          </Space>
        }
      >
        <Table<ProviderOut>
          rowKey={(r) => String(r.id)}
          loading={loading}
          columns={columns}
          dataSource={providers}
          pagination={false}
          locale={{
            emptyText: (
              <Empty description="尚未配置任何 Provider，点击右上角「新增 Provider」并可使用 Colab 8001 一键预设" />
            ),
          }}
        />
      </Card>

      <Modal
        title={editing ? `编辑 Provider：${editing.name}` : '新增 LLM Provider'}
        open={modalOpen}
        width={720}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleSave()}
        confirmLoading={saving}
        okText={editing ? '保存修改' : '确认创建'}
        destroyOnClose
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Alert
            type="warning"
            showIcon
            message="快速预设与密钥提示"
            description="留空保留现有 API Key，本地无密码服务（如 8001 端口 llama.cpp）可不填或清空。"
            action={
              <Button size="small" type="primary" icon={<ThunderboltOutlined />} onClick={applyColabPreset}>
                Colab llama.cpp (8001)
              </Button>
            }
          />

          <Form<ProviderFormValues> form={form} layout="vertical">
            <Row gutter={16}>
              <Col span={12}>
                <Form.Item
                  label="节点名称"
                  name="name"
                  rules={[{ required: true, message: '请输入 Provider 名称' }]}
                >
                  <Input placeholder="例如：Colab Qwen4 8001" />
                </Form.Item>
              </Col>
              <Col span={12}>
                <Form.Item
                  label="角色槽位 (role_slot)"
                  name="role_slot"
                  tooltip="fast 用于低延迟实盘决策；reasoning 用于复杂分析；eval 可隔离给离线回放测评使用"
                  rules={[{ required: true, message: '请选择角色槽位' }]}
                >
                  <Select options={ROLE_SLOT_OPTIONS} />
                </Form.Item>
              </Col>
            </Row>

            <Row gutter={16}>
              <Col span={14}>
                <Form.Item
                  label="Base URL"
                  name="base_url"
                  tooltip="OpenAI 兼容接口根路径（需以 /v1 结尾，受 SSRF 白名单保护）"
                  rules={[{ required: true, message: '请输入 Base URL' }]}
                >
                  <Input placeholder="http://127.0.0.1:8001/v1" />
                </Form.Item>
              </Col>
              <Col span={10}>
                <Form.Item
                  label="模型名称 (model)"
                  name="model"
                  rules={[{ required: true, message: '请输入模型 ID' }]}
                >
                  <Input placeholder="himalaya-qwen4-35b-a3b-uncensored" />
                </Form.Item>
              </Col>
            </Row>

            <Row gutter={16}>
              <Col span={editing?.has_api_key ? 15 : 24}>
                <Form.Item
                  label="API Key"
                  name="api_key"
                  extra={
                    editing
                      ? `当前状态：${editing.has_api_key ? `已配置 (${editing.api_key_masked || '已加密'})` : '未配置（无密码）'}；留空保留现有 API Key，本地无密码服务（如 8001 端口 llama.cpp）可不填或清空。`
                      : '本地无密码服务（如 8001 端口 llama.cpp）可不填。'
                  }
                >
                  <Input.Password
                    disabled={Boolean(clearApiKey)}
                    placeholder={editing?.has_api_key ? '留空保留原密钥，或输入新密钥轮换' : '无密码服务请留空'}
                  />
                </Form.Item>
              </Col>
              {editing?.has_api_key && (
                <Col span={9}>
                  <Form.Item
                    label="清空现有 API Key"
                    name="clear_api_key"
                    valuePropName="checked"
                    tooltip="开启后将在保存时清除数据库中的现有加密 API Key"
                  >
                    <Switch checkedChildren="保存时清空" unCheckedChildren="保留/覆盖" />
                  </Form.Item>
                </Col>
              )}
            </Row>

            <Row gutter={16}>
              <Col span={14}>
                <Form.Item
                  label="结构化输出模式 (response_format_mode)"
                  name="response_format_mode"
                  tooltip="控制请求 OpenAI-compat API 时是否附带 response_format 参数"
                >
                  <Select options={RESPONSE_FORMAT_OPTIONS} />
                </Form.Item>
              </Col>
              <Col span={10}>
                <Form.Item
                  label="传递 chat_template_kwargs"
                  name="send_chat_template_kwargs"
                  valuePropName="checked"
                  tooltip="部分 llama.cpp / vLLM 模板支持通过 chat_template_kwargs 控制 <think> 开关"
                >
                  <Switch checkedChildren="开启发送" unCheckedChildren="不发送" />
                </Form.Item>
              </Col>
            </Row>

            <Row gutter={16}>
              <Col span={8}>
                <Form.Item label="连接超时 (秒)" name="timeout_connect_s" rules={[{ required: true }]}>
                  <InputNumber min={0.5} max={30} step={0.5} style={{ width: '100%' }} />
                </Form.Item>
              </Col>
              <Col span={8}>
                <Form.Item label="读取超时 (秒)" name="timeout_read_s" rules={[{ required: true }]}>
                  <InputNumber min={1} max={120} style={{ width: '100%' }} />
                </Form.Item>
              </Col>
              <Col span={8}>
                <Form.Item label="单次最大 Token" name="max_tokens" rules={[{ required: true }]}>
                  <InputNumber min={32} max={8192} step={128} style={{ width: '100%' }} />
                </Form.Item>
              </Col>
            </Row>

            <Row gutter={16}>
              <Col span={12}>
                <Form.Item
                  label="每分钟请求上限 (rpm_limit)"
                  name="rpm_limit"
                  tooltip="防止多交易对同时触发打爆单卡显存"
                  rules={[{ required: true }]}
                >
                  <InputNumber min={1} max={6000} style={{ width: '100%' }} />
                </Form.Item>
              </Col>
              <Col span={12}>
                <Form.Item
                  label="每日 Token 预算上限 (daily_token_limit)"
                  name="daily_token_limit"
                  rules={[{ required: true }]}
                >
                  <InputNumber min={1000} max={1000000000} step={100000} style={{ width: '100%' }} />
                </Form.Item>
              </Col>
            </Row>
          </Form>
        </Space>
      </Modal>
    </Space>
  );
};
