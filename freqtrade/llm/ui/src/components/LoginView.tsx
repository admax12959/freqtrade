import React, { useState } from 'react';
import { LockOutlined, RobotOutlined, UserOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Form, Input, Space, Typography } from 'antd';
import { useAuth } from '../auth/AuthContext';

export const LoginView: React.FC = () => {
  const { login } = useAuth();
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleFinish = async (values: { username: string; password: string }) => {
    setSubmitting(true);
    setErrorMsg(null);
    try {
      await login(values.username.trim(), values.password);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '登录失败，请检查用户名与密码。');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="llm-login-shell">
      <Card className="llm-login-card" bordered>
        <Space direction="vertical" size="large" style={{ width: '100%' }}>
          <Space direction="vertical" size={4} style={{ width: '100%', textAlign: 'center' }}>
            <RobotOutlined style={{ fontSize: 36, color: '#1677ff' }} />
            <Typography.Title level={3} style={{ margin: 0 }}>
              Freqtrade Qwen 4 智能控制台
            </Typography.Title>
            <Typography.Text type="secondary">
              请使用 Freqtrade API Server 账号登录（JWT 仅保存在当前浏览器会话中）
            </Typography.Text>
          </Space>

          {errorMsg && <Alert type="error" showIcon message="登录失败" description={errorMsg} />}

          <Form layout="vertical" onFinish={handleFinish} autoComplete="off">
            <Form.Item
              label="用户名"
              name="username"
              rules={[{ required: true, message: '请输入 api_server.username' }]}
            >
              <Input prefix={<UserOutlined />} placeholder="对应 config.json 中的 api_server.username" size="large" />
            </Form.Item>
            <Form.Item
              label="密码"
              name="password"
              rules={[{ required: true, message: '请输入 api_server.password' }]}
            >
              <Input.Password
                prefix={<LockOutlined />}
                placeholder="对应 config.json 中的 api_server.password"
                size="large"
              />
            </Form.Item>
            <Form.Item style={{ marginBottom: 0 }}>
              <Button type="primary" htmlType="submit" block size="large" loading={submitting}>
                登录控制台
              </Button>
            </Form.Item>
          </Form>
        </Space>
      </Card>
    </div>
  );
};
