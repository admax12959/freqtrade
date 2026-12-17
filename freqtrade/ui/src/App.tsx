import { useEffect } from 'react';
import { CodeHighlightAdapterProvider, createHighlightJsAdapter } from '@mantine/code-highlight';
import { Badge, createTheme, MantineProvider, Table } from '@mantine/core';
import { DatesProvider } from '@mantine/dates';
import { ModalsProvider } from '@mantine/modals';
import { Notifications } from '@mantine/notifications';
import hljs from 'highlight.js/lib/core';
import diffLang from 'highlight.js/lib/languages/diff';
import jsonLang from 'highlight.js/lib/languages/json';
import markdownLang from 'highlight.js/lib/languages/markdown';
import pythonLang from 'highlight.js/lib/languages/python';
import { BrowserRouter } from 'react-router-dom';
import { CommandSpotlight } from '@/components/shell/CommandSpotlight';
import { PageErrorBoundary } from '@/core/capability/BotCapabilityGuard';
import { changeAppLocale } from '@/i18n';
import { AppRoutes } from '@/routes';
import { useUiStore } from '@/store/uiStore';

hljs.registerLanguage('python', pythonLang);
hljs.registerLanguage('json', jsonLang);
hljs.registerLanguage('diff', diffLang);
hljs.registerLanguage('markdown', markdownLang);

const codeHighlightAdapter = createHighlightJsAdapter(hljs);

const theme = createTheme({
  components: {
    TableTh: Table.Th.extend({
      defaultProps: { style: { whiteSpace: 'nowrap' } },
    }),
    Badge: Badge.extend({
      defaultProps: { style: { flexShrink: 0, whiteSpace: 'nowrap' } },
    }),
  },
});

export function App() {
  const locale = useUiStore((s) => s.locale);

  useEffect(() => {
    changeAppLocale(locale);
  }, [locale]);

  return (
    <MantineProvider defaultColorScheme="dark" theme={theme}>
      <CodeHighlightAdapterProvider adapter={codeHighlightAdapter}>
        <DatesProvider settings={{ locale: locale === 'zh-CN' ? 'zh-cn' : 'en' }}>
          <ModalsProvider>
            <Notifications position="top-right" />
            <PageErrorBoundary fallbackTitle="Application Error">
              <BrowserRouter>
                <CommandSpotlight />
                <AppRoutes />
              </BrowserRouter>
            </PageErrorBoundary>
          </ModalsProvider>
        </DatesProvider>
      </CodeHighlightAdapterProvider>
    </MantineProvider>
  );
}
