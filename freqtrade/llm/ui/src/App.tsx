import React, { useState } from 'react';
import {
  ApiOutlined,
  BarChartOutlined,
  FileTextOutlined,
  HistoryOutlined,
  LogoutOutlined,
  RobotOutlined,
  SwapLeftOutlined,
} from '@ant-design/icons';
import { App as AntdApp, Button, ConfigProvider, Layout, Menu, Space, Tag, Typography } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { AuthProvider, useAuth } from './auth/AuthContext';
import { LoginView } from './components/LoginView';
import { EvalPage } from './pages/EvalPage';
import { LogsPage } from './pages/LogsPage';
import { PromptsPage } from './pages/PromptsPage';
import { ProvidersPage } from './pages/ProvidersPage';

type TabKey = 'providers' | 'prompts' | 'logs' | 'eval';

const MENU_ITEMS = [
  { key: 'providers', icon: <ApiOutlined />, label: 'Provider 配置' },
  { key: 'prompts', icon: <FileTextOutlined />, label: '提示词配置' },
  { key: 'logs', icon: <HistoryOutlined />, label: '请求记录' },
  { key: 'eval', icon: <BarChartOutlined />, label: '效果测评' },
];

const PAGE_TITLES: Record<TabKey, string> = {
  providers: 'Provider 模型节点配置',
  prompts: '提示词版本管理与试跑',
  logs: '运行状态与请求审计记录',
  eval: '实盘归因与离线 A/B 效果测评',
};

const ConsoleShell: React.FC = () => {
  const { isAuthenticated, username, logout } = useAuth();
  const [activeTab, setActiveTab] = useState<TabKey>('logs');

  if (!isAuthenticated) {
    return <LoginView />;
  }

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Layout.Sider breakpoint="lg" collapsedWidth={64} theme="dark" width={220}>
        <div style={{ padding: '18px 16px', color: '#fff', display: 'flex', alignItems: 'center', gap: 10 }}>
          <RobotOutlined style={{ fontSize: 22, color: '#4096ff' }} />
          <Typography.Text strong style={{ color: '#fff', fontSize: 15 }}>
            Qwen 4 控制台
          </Typography.Text>
        </div>
        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={[activeTab]}
          items={MENU_ITEMS}
          onClick={({ key }) => setActiveTab(key as TabKey)}
        />
      </Layout.Sider>

      <Layout>
        <Layout.Header
          style={{
            background: '#fff',
            padding: '0 24px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            borderBottom: '1px solid #f0f0f0',
          }}
        >
          <Space>
            <Typography.Title level={4} style={{ margin: 0 }}>
              {PAGE_TITLES[activeTab]}
            </Typography.Title>
            <Tag color="blue">Binance 永续合约</Tag>
          </Space>
          <Space>
            <Button href="/" icon={<SwapLeftOutlined />} type="link">
              返回 FreqUI
            </Button>
            {username && <Tag>{username}</Tag>}
            <Button icon={<LogoutOutlined />} onClick={logout}>
              退出登录
            </Button>
          </Space>
        </Layout.Header>

        <Layout.Content style={{ padding: 24 }}>
          {activeTab === 'providers' && <ProvidersPage />}
          {activeTab === 'prompts' && <PromptsPage />}
          {activeTab === 'logs' && <LogsPage />}
          {activeTab === 'eval' && <EvalPage />}
        </Layout.Content>
      </Layout>
    </Layout>
  );
};

export const App: React.FC = () => (
  <ConfigProvider locale={zhCN}>
    <AntdApp>
      <AuthProvider>
        <ConsoleShell />
      </AuthProvider>
    </AntdApp>
  </ConfigProvider>
);

export default App;
