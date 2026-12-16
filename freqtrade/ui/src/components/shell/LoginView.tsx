import { useState } from 'react';
import {
  Accordion,
  Alert,
  Badge,
  Button,
  Center,
  Container,
  Divider,
  Group,
  Paper,
  PasswordInput,
  SegmentedControl,
  Stack,
  Text,
  TextInput,
  Title,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { IconAlertCircle, IconPlugConnected } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { changeAppLocale } from '@/i18n';
import { isBotAuthenticated, useBotStore } from '@/store/botStore';
import { useUiStore } from '@/store/uiStore';

interface LoginFormValues {
  name: string;
  baseUrl: string;
  username: string;
  password: string;
  wsToken: string;
}

export function LoginView() {
  const { t } = useTranslation('common');
  const navigate = useNavigate();
  const bots = useBotStore((s) => s.bots);
  const loginBot = useBotStore((s) => s.loginBot);
  const selectBot = useBotStore((s) => s.selectBot);
  const locale = useUiStore((s) => s.locale);
  const setLocale = useUiStore((s) => s.setLocale);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const form = useForm<LoginFormValues>({
    initialValues: {
      name: locale === 'zh-CN' ? '本地节点' : 'Local Bot',
      baseUrl: '',
      username: 'freqtrader',
      password: '',
      wsToken: '',
    },
    validate: {
      baseUrl: (v) => {
        const trimmed = v.trim();
        if (!trimmed) {
          return null;
        }
        return /^https?:\/\/.+/.test(trimmed) ? null : t('auth.invalidBaseUrl');
      },
      username: (v) => (v.trim().length > 0 ? null : t('auth.username')),
      password: (v) => (v.length > 0 ? null : t('auth.password')),
    },
  });

  const handleSubmit = form.onSubmit(async (values) => {
    setSubmitting(true);
    setError(null);
    try {
      await loginBot({
        name: values.name,
        baseUrl: values.baseUrl,
        username: values.username,
        password: values.password,
        authMode: 'jwt',
        wsToken: values.wsToken,
      });
      navigate('/', { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : t('auth.failed'));
    } finally {
      setSubmitting(false);
    }
  });

  const authenticatedBots = bots.filter((b) => isBotAuthenticated(b));

  return (
    <Center mih="100vh" p="md">
      <Container size="xs" w="100%">
        <Paper withBorder shadow="sm" p="xl" radius="md">
          <Stack gap="md">
            <Group justify="space-between" align="center">
              <Title order={3}>{t('app.brand')}</Title>
              <SegmentedControl
                size="xs"
                value={locale}
                onChange={(v) => {
                  const next = v === 'en' ? 'en' : 'zh-CN';
                  const currentName = form.values.name.trim();
                  if (!currentName || currentName === 'Local Bot' || currentName === '本地节点') {
                    form.setFieldValue('name', next === 'zh-CN' ? '本地节点' : 'Local Bot');
                  }
                  setLocale(next);
                  changeAppLocale(next);
                }}
                data={[
                  { label: '中文', value: 'zh-CN' },
                  { label: 'EN', value: 'en' },
                ]}
              />
            </Group>

            {error ? (
              <Alert color="red" variant="light" icon={<IconAlertCircle size={16} />}>
                {error}
              </Alert>
            ) : null}

            <form onSubmit={handleSubmit}>
              <Stack gap="sm">
                <TextInput
                  required
                  label={t('auth.username')}
                  autoComplete="username"
                  {...form.getInputProps('username')}
                />
                <PasswordInput
                  required
                  label={t('auth.password')}
                  autoComplete="current-password"
                  {...form.getInputProps('password')}
                />
                <Accordion variant="default">
                  <Accordion.Item value="advanced">
                    <Accordion.Control>
                      <Text size="xs" c="dimmed">
                        {t('auth.advancedRemote')}
                      </Text>
                    </Accordion.Control>
                    <Accordion.Panel>
                      <Stack gap="xs">
                        <TextInput
                          label={t('auth.apiUrl')}
                          placeholder={t('auth.apiUrlPlaceholder')}
                          {...form.getInputProps('baseUrl')}
                        />
                        <TextInput
                          label={t('auth.botName')}
                          placeholder={t('auth.botNamePlaceholder')}
                          {...form.getInputProps('name')}
                        />
                        <TextInput
                          label={t('auth.wsToken')}
                          placeholder={t('auth.wsTokenPlaceholder')}
                          {...form.getInputProps('wsToken')}
                        />
                      </Stack>
                    </Accordion.Panel>
                  </Accordion.Item>
                </Accordion>
                <Button
                  type="submit"
                  loading={submitting}
                  leftSection={<IconPlugConnected size={16} />}
                  mt="xs"
                >
                  {t('auth.submit')}
                </Button>
              </Stack>
            </form>

            {authenticatedBots.length > 0 ? (
              <>
                <Divider label={t('auth.savedBots')} />
                <Stack gap="xs">
                  {authenticatedBots.map((b) => (
                    <Group key={b.id} justify="space-between">
                      <Group gap="xs" miw={0}>
                        <Text size="sm" fw={500} truncate>
                          {b.name}
                        </Text>
                        <Badge size="xs" variant="light">
                          {b.authMode.toUpperCase()}
                        </Badge>
                      </Group>
                      <Button
                        size="xs"
                        variant="light"
                        onClick={() => {
                          selectBot(b.id);
                          navigate('/', { replace: true });
                        }}
                      >
                        {t('app.switchBot')}
                      </Button>
                    </Group>
                  ))}
                </Stack>
              </>
            ) : null}
          </Stack>
        </Paper>
      </Container>
    </Center>
  );
}
