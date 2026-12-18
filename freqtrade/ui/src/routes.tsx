import type { ReactNode } from 'react';
import { Navigate, Route, Routes } from 'react-router-dom';
import { AppShellLayout } from '@/components/shell/AppShellLayout';
import { LoginView } from '@/components/shell/LoginView';
import { BacktestPage } from '@/pages/backtest';
import { ChartsPage } from '@/pages/charts';
import { DashboardPage } from '@/pages/dashboard';
import {
  LlmEvalPage,
  LlmEvalRunDetailPage,
  LlmLogDetailPage,
  LlmLogsPage,
  LlmPromptDetailPage,
  LlmPromptsPage,
  LlmProviderDetailPage,
  LlmProvidersPage,
} from '@/pages/llm';
import { LogsPage } from '@/pages/logs';
import { NotificationsPage } from '@/pages/notifications';
import { SettingsPage } from '@/pages/settings';
import { TradePage } from '@/pages/trade';
import { InspectorPage, RecordsPage, SymbolsPage, WickLayout } from '@/pages/wick';
import { isBotAuthenticated, useBotStore } from '@/store/botStore';

function RequireAuth({ children }: { children: ReactNode }) {
  const bots = useBotStore((s) => s.bots);
  const activeBotId = useBotStore((s) => s.activeBotId);
  const activeBot = bots.find((b) => b.id === activeBotId);
  const hasAnyAuthed = isBotAuthenticated(activeBot) || bots.some((b) => isBotAuthenticated(b));

  if (!hasAnyAuthed) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginView />} />
      <Route
        element={
          <RequireAuth>
            <AppShellLayout />
          </RequireAuth>
        }
      >
        <Route path="/" element={<DashboardPage />} />
        <Route path="/trade" element={<TradePage />} />
        <Route path="/charts" element={<ChartsPage />} />
        <Route path="/backtest" element={<BacktestPage />} />
        <Route path="/llm/providers" element={<LlmProvidersPage />} />
        <Route path="/llm/providers/:providerId" element={<LlmProviderDetailPage />} />
        <Route path="/llm/prompts" element={<LlmPromptsPage />} />
        <Route path="/llm/prompts/:promptId" element={<LlmPromptDetailPage />} />
        <Route path="/llm/logs" element={<LlmLogsPage />} />
        <Route path="/llm/logs/:traceId" element={<LlmLogDetailPage />} />
        <Route path="/llm/eval" element={<LlmEvalPage />} />
        <Route path="/llm/eval/runs/:runId" element={<LlmEvalRunDetailPage />} />
        <Route path="/wick" element={<WickLayout />}>
          <Route index element={<InspectorPage />} />
          <Route path="symbols" element={<SymbolsPage />} />
          <Route path="records" element={<RecordsPage />} />
          <Route path="records/:episodeId" element={<RecordsPage />} />
        </Route>
        <Route path="/logs" element={<LogsPage />} />
        <Route path="/notifications" element={<NotificationsPage />} />
        <Route path="/settings" element={<SettingsPage />} />

        {/* Legacy route redirects */}
        <Route path="/graph" element={<Navigate to="/charts" replace />} />
        <Route path="/llm-ui" element={<Navigate to="/llm/logs" replace />} />
        <Route path="/llm-ui/providers" element={<Navigate to="/llm/providers" replace />} />
        <Route path="/llm-ui/prompts" element={<Navigate to="/llm/prompts" replace />} />
        <Route path="/llm-ui/eval" element={<Navigate to="/llm/eval" replace />} />
        <Route path="/llm-ui/*" element={<Navigate to="/llm/logs" replace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
