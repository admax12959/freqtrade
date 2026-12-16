import '@mantine/core/styles.css';
import '@mantine/notifications/styles.css';
import '@mantine/dates/styles.css';
import '@mantine/spotlight/styles.css';
import '@mantine/code-highlight/styles.css';

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { initI18n } from '@/i18n';
import { initBotRuntimeBridge } from '@/store/botStore';
import { useUiStore } from '@/store/uiStore';
import { App } from './App';

initI18n(useUiStore.getState().locale);
initBotRuntimeBridge();

const rootEl = document.getElementById('root');
if (rootEl) {
  createRoot(rootEl).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}
