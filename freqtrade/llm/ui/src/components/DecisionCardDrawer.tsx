import React from 'react';
import {
  Alert,
  Col,
  Collapse,
  Descriptions,
  Drawer,
  Progress,
  Row,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd';
import type { LlmLogDetail } from '../api/types';
import {
  actionTagMeta,
  formatDateTime,
  formatMs,
  formatNum,
  gateTagMeta,
  hasErrorClass,
  safeJsonStringify,
  shortHash,
} from '../utils/format';

interface DecisionCardDrawerProps {
  open: boolean;
  loading: boolean;
  detail: LlmLogDetail | null;
  error: string | null;
  onClose: () => void;
}

const PreBlock: React.FC<{ text: string; copyable?: boolean }> = ({ text, copyable = true }) => (
  <Typography.Paragraph
    copyable={copyable && text ? { text } : false}
    style={{ marginBottom: 0 }}
  >
    <pre className="llm-pre-block">{text || '（空）'}</pre>
  </Typography.Paragraph>
);

export const DecisionCardDrawer: React.FC<DecisionCardDrawerProps> = ({
  open,
  loading,
  detail,
  error,
  onClose,
}) => {
  const actionMeta = actionTagMeta(detail?.action);
  const gateMeta = gateTagMeta(detail?.gate_outcome);
  const confidencePct =
    detail?.confidence !== null && detail?.confidence !== undefined
      ? Math.max(0, Math.min(100, Math.round((detail.confidence <= 1 ? detail.confidence * 100 : detail.confidence))))
      : 0;
  const riskScalePct =
    detail?.risk_scale !== null && detail?.risk_scale !== undefined
      ? Math.max(0, Math.min(100, Math.round((detail.risk_scale <= 1 ? detail.risk_scale * 100 : detail.risk_scale))))
      : 0;

  return (
    <Drawer
      title={
        <Space>
          <span>决策卡片详情（DecisionCard）</span>
          {detail && <Tag color={actionMeta.color}>{actionMeta.label}</Tag>}
          {detail?.gate_outcome && <Tag color={gateMeta.color}>{gateMeta.label}</Tag>}
        </Space>
      }
      width={780}
      open={open}
      onClose={onClose}
      destroyOnClose
    >
      {loading ? (
        <div style={{ textAlign: 'center', padding: '48px 0' }}>
          <Spin tip="正在加载请求链路详情..." />
        </div>
      ) : error ? (
        <Alert type="error" showIcon message="读取决策详情失败" description={error} />
      ) : !detail ? (
        <Alert type="info" showIcon message="暂无记录" />
      ) : (
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          {hasErrorClass(detail.error_class) && (
            <Alert
              type="error"
              showIcon
              message={`异常分类：${detail.error_class}${detail.http_status ? ` (HTTP ${detail.http_status})` : ''}`}
              description={detail.error_detail || '未返回额外异常说明'}
            />
          )}

          <Descriptions bordered size="small" column={2}>
            <Descriptions.Item label="Trace ID">
              <Typography.Text copyable={{ text: detail.trace_id }} code>
                {detail.trace_id}
              </Typography.Text>
            </Descriptions.Item>
            <Descriptions.Item label="交易对 / 周期">
              {detail.pair} ({detail.timeframe})
            </Descriptions.Item>
            <Descriptions.Item label="记录时间 (UTC)">
              {formatDateTime(detail.ts_utc)}
            </Descriptions.Item>
            <Descriptions.Item label="K线时间">
              {formatDateTime(detail.candle_ts)}
            </Descriptions.Item>
            <Descriptions.Item label="Provider ID">
              {detail.provider_id ?? '-'}
            </Descriptions.Item>
            <Descriptions.Item label="Prompt 版本 / Hash">
              <Space size={4}>
                <span>#{detail.prompt_version_id ?? '-'}</span>
                {detail.prompt_hash && (
                  <Tag>
                    <Typography.Text copyable={{ text: detail.prompt_hash }}>
                      {shortHash(detail.prompt_hash)}
                    </Typography.Text>
                  </Tag>
                )}
              </Space>
            </Descriptions.Item>
            <Descriptions.Item label="候选信号">
              {detail.was_entry_candidate ? `是 (${detail.candidate_side || '-'})` : '否'}
            </Descriptions.Item>
            <Descriptions.Item label="关联交易 Trade ID">
              {detail.linked_trade_id !== null && detail.linked_trade_id !== undefined ? (
                <Tag color="geekblue">#{detail.linked_trade_id}</Tag>
              ) : (
                '未关联成交'
              )}
            </Descriptions.Item>
            <Descriptions.Item label="参考价格">
              {detail.ref_price ?? '-'}
            </Descriptions.Item>
            <Descriptions.Item label="Token 消耗">
              输入 {detail.prompt_tokens ?? '-'} / 输出 {detail.completion_tokens ?? '-'}
            </Descriptions.Item>
          </Descriptions>

          <Row gutter={16}>
            <Col span={12}>
              <Typography.Text strong>信号置信度（confidence）</Typography.Text>
              <Progress
                percent={confidencePct}
                status={detail.confidence === null ? 'exception' : 'active'}
                format={() => (detail.confidence !== null ? formatNum(detail.confidence, 3) : '-')}
              />
            </Col>
            <Col span={12}>
              <Typography.Text strong>仓位风险缩放系数（risk_scale）</Typography.Text>
              <Progress
                percent={riskScalePct}
                strokeColor="#722ed1"
                format={() => (detail.risk_scale !== null ? formatNum(detail.risk_scale, 3) : '-')}
              />
            </Col>
          </Row>

          <Descriptions title="四阶段耗时分解" bordered size="small" column={4}>
            <Descriptions.Item label="队列等待">{formatMs(detail.queue_wait_ms)}</Descriptions.Item>
            <Descriptions.Item label="HTTP 请求">{formatMs(detail.http_ms)}</Descriptions.Item>
            <Descriptions.Item label="JSON 解析">{formatMs(detail.parse_ms)}</Descriptions.Item>
            <Descriptions.Item label="总耗时">{formatMs(detail.total_ms)}</Descriptions.Item>
          </Descriptions>

          <Collapse
            defaultActiveKey={['parsed', 'thinking']}
            items={[
              {
                key: 'parsed',
                label: '解析后的结构化 JSON 决策（Parsed JSON）',
                children: <PreBlock text={safeJsonStringify(detail.parsed_decision)} />,
              },
              {
                key: 'thinking',
                label: '模型推理链（<think> 内容）',
                children: <PreBlock text={detail.thinking_text || ''} />,
              },
              {
                key: 'raw',
                label: '模型原始输出（raw_output）',
                children: <PreBlock text={detail.raw_output || ''} />,
              },
              {
                key: 'system',
                label: '渲染后系统提示词（Rendered System Prompt）',
                children: <PreBlock text={detail.rendered_system || ''} />,
              },
              {
                key: 'user',
                label: '渲染后用户提示词（Rendered User Prompt）',
                children: <PreBlock text={detail.rendered_user || ''} />,
              },
              {
                key: 'snapshot',
                label: '冻结行情输入快照（input_snapshot）',
                children: <PreBlock text={safeJsonStringify(detail.input_snapshot)} />,
              },
            ]}
          />
        </Space>
      )}
    </Drawer>
  );
};
