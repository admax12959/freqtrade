import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Anchor,
  Badge,
  Button,
  Code,
  CopyButton,
  Group,
  Modal,
  Paper,
  ScrollArea,
  SegmentedControl,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  Tabs,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconCheck,
  IconCopy,
  IconEye,
  IconGitFork,
  IconLink,
  IconPlus,
  IconRefresh,
  IconSearch,
  IconTrash,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  circuitBadgeColor,
  formatCircuitLabel,
  formatUtcTimestamp,
  isAbortError,
  isProviderUnhealthy,
  shortHash,
} from '@/components/llm/formatters';
import { LlmDeleteConfirmModal } from '@/components/llm/LlmDeleteConfirmModal';
import {
  parseLlmStructuredError,
  resolveCertificateBadge,
} from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { PromptFormModal } from '@/components/llm/PromptFormModal';
import { StrategyBindingModal } from '@/components/llm/StrategyBindingModal';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { llmApi } from '@/core/api/llmApi';
import type {
  LLMRole,
  PromptTemplateOut,
  PromptVersionOut,
  StrategyBindingOut,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useCoyoteBoolean } from '@/core/timing/useCoyoteGrace';
import { useBotStore } from '@/store/botStore';
import { hasCouncilCapability, useLlmStore } from '@/store/llmStore';

const ROLES: readonly LLMRole[] = ['reviewer', 'critic'];

export function LlmPromptsPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (activeBotId ? s.runtimeByBot[activeBotId] : undefined));
  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const fetchPromptsStore = useLlmStore((s) => s.fetchPrompts);
  const fetchProvidersStore = useLlmStore((s) => s.fetchProviders);
  const fetchTemplatesStore = useLlmStore((s) => s.fetchTemplates);
  const fetchBindingsStore = useLlmStore((s) => s.fetchBindings);
  const fetchStatusStore = useLlmStore((s) => s.fetchStatus);
  const setSelectedStrategy = useLlmStore((s) => s.setSelectedStrategy);

  const prompts = useMemo(() => botLlm?.prompts ?? [], [botLlm?.prompts]);
  const providers = useMemo(() => botLlm?.providers ?? [], [botLlm?.providers]);
  const templates = useMemo(() => botLlm?.templates ?? [], [botLlm?.templates]);
  const bindings = useMemo(() => botLlm?.bindings ?? [], [botLlm?.bindings]);
  const bindingsMeta = botLlm?.bindingsMeta ?? null;
  const llmStatus = botLlm?.status ?? null;
  const currentStrategy =
    botLlm?.selectedStrategy ??
    llmStatus?.active_strategy ??
    bindingsMeta?.quant_strategy ??
    runtime?.showConfig?.strategy ??
    null;

  const councilSupported = Boolean(
    activeBotId && hasCouncilCapability(llmStatus) && !botLlm?.councilUnsupported,
  );
  const needsStrategySelector = Boolean(
    councilSupported &&
      llmStatus &&
      llmStatus.runtime_attached === false &&
      (!llmStatus.active_strategy || Boolean(botLlm?.selectedStrategy)),
  );

  const tabParam = searchParams.get('tab');
  const activeTab =
    tabParam === 'bindings' || tabParam === 'templates' ? tabParam : 'versions';

  const setActiveTab = (tab: string) => {
    const next = new URLSearchParams(searchParams);
    if (tab === 'versions') {
      next.delete('tab');
    } else {
      next.set('tab', tab);
    }
    setSearchParams(next, { replace: true });
  };

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const showSkeleton = useCoyoteBoolean(loading && prompts.length === 0, 200);

  // List filters
  const [searchQuery, setSearchQuery] = useState('');
  const [roleFilter, setRoleFilter] = useState<'all' | LLMRole>('all');
  const [includeArchived, setIncludeArchived] = useState(false);

  // Strategy options for standalone webserver mode
  const [availableStrategies, setAvailableStrategies] = useState<string[]>([]);

  // Modals
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [forkSource, setForkSource] = useState<PromptVersionOut | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<PromptVersionOut | null>(null);
  const [deleting, setDeleting] = useState(false);

  const [bindModalOpen, setBindModalOpen] = useState(false);
  const [bindRole, setBindRole] = useState<LLMRole>('reviewer');
  const [bindPrefillPrompt, setBindPrefillPrompt] = useState<PromptVersionOut | null>(null);

  const [cloningTemplateId, setCloningTemplateId] = useState<string | null>(null);
  const [inspectTemplate, setInspectTemplate] = useState<PromptTemplateOut | null>(null);

  const loadData = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await Promise.all([
        fetchPromptsStore(activeBotId, includeArchived),
        fetchProvidersStore(activeBotId),
        fetchTemplatesStore(activeBotId),
        fetchStatusStore(activeBotId),
        fetchBindingsStore(activeBotId),
      ]);
    } catch (err) {
      if (!isAbortError(err)) {
        setError(parseLlmStructuredError(err, t).message);
      }
    } finally {
      setLoading(false);
    }
  }, [
    activeBotId,
    includeArchived,
    fetchBindingsStore,
    fetchPromptsStore,
    fetchProvidersStore,
    fetchStatusStore,
    fetchTemplatesStore,
    t,
  ]);

  useEffect(() => {
    void loadData();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-prompts:${activeBotId}`);
        resourceCoordinator.abort(`llm-templates:${activeBotId}`);
        resourceCoordinator.abort(`llm-bindings:${activeBotId}`);
      }
    };
  }, [activeBotId, loadData]);

  useEffect(() => {
    setAvailableStrategies([]);
    if (!activeBotId || !needsStrategySelector) {
      return;
    }
    const token = resourceCoordinator.begin(`llm-strategies:${activeBotId}`, activeBotId);
    freqtradeApi
      .strategies(activeBotId, { signal: token.signal })
      .then((resp) => {
        if (resourceCoordinator.isCurrent(token)) {
          setAvailableStrategies(Array.isArray(resp.strategies) ? resp.strategies : []);
        }
      })
      .catch(() => {
        // Non-fatal fallback
      });
  }, [activeBotId, needsStrategySelector]);

  const strategyOptions = useMemo(() => {
    const set = new Set<string>();
    for (const s of availableStrategies) {
      if (s) set.add(s);
    }
    for (const b of bindings) {
      if (b.quant_strategy) set.add(b.quant_strategy);
    }
    if (runtime?.showConfig?.strategy) {
      set.add(runtime.showConfig.strategy);
    }
    if (botLlm?.selectedStrategy) {
      set.add(botLlm.selectedStrategy);
    }
    return Array.from(set).sort();
  }, [availableStrategies, bindings, botLlm?.selectedStrategy, runtime?.showConfig?.strategy]);

  const promptById = useMemo(() => {
    const map = new Map<string, PromptVersionOut>();
    for (const p of prompts) {
      map.set(p.id, p);
    }
    return map;
  }, [prompts]);

  const providerById = useMemo(() => {
    const map = new Map<string, (typeof providers)[number]>();
    for (const p of providers) {
      map.set(p.id, p);
    }
    return map;
  }, [providers]);

  const bindingByRole = useMemo(() => {
    const map = new Map<LLMRole, StrategyBindingOut>();
    for (const b of bindings) {
      if (b.role === 'reviewer' || b.role === 'critic') {
        map.set(b.role, b);
      }
    }
    return map;
  }, [bindings]);

  const filteredPrompts = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return prompts.filter((p) => {
      if (!includeArchived && p.is_archived) {
        return false;
      }
      if (roleFilter !== 'all' && (p.role ?? 'reviewer') !== roleFilter) {
        return false;
      }
      if (!q) {
        return true;
      }
      return (
        p.profile.toLowerCase().includes(q) ||
        p.version.toLowerCase().includes(q) ||
        p.prompt_hash.toLowerCase().includes(q)
      );
    });
  }, [prompts, includeArchived, roleFilter, searchQuery]);

  const openCreateModal = (source?: PromptVersionOut | null) => {
    setForkSource(source ?? null);
    setCreateModalOpen(true);
  };

  const openBindModal = (role: LLMRole, prefillPrompt?: PromptVersionOut | null) => {
    setBindRole(role);
    setBindPrefillPrompt(prefillPrompt ?? null);
    setBindModalOpen(true);
  };

  const handleConfirmDelete = async () => {
    if (!activeBotId || !deleteTarget) {
      return;
    }
    setDeleting(true);
    try {
      const res = await llmApi.deletePrompt(activeBotId, deleteTarget.id);
      notifications.show({
        color: res.disposition === 'archived' ? 'orange' : 'teal',
        message:
          res.disposition === 'archived'
            ? t('prompts.deleteModal.archivedSuccess', {
                name: `${deleteTarget.profile}@${deleteTarget.version}`,
              })
            : t('prompts.deleteModal.deletedSuccess', {
                name: `${deleteTarget.profile}@${deleteTarget.version}`,
              }),
      });
      setDeleteTarget(null);
      await fetchPromptsStore(activeBotId, includeArchived);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setDeleting(false);
    }
  };

  const handleCloneTemplate = async (tpl: PromptTemplateOut) => {
    if (!activeBotId) {
      return;
    }
    setCloningTemplateId(tpl.template_id);
    try {
      const created = await llmApi.createPrompt(activeBotId, {
        profile: tpl.profile,
        role: tpl.role,
        source_template_id: tpl.template_id,
        system_template: tpl.system_template,
        user_template: tpl.user_template,
        required_vars: [...tpl.required_vars],
        temperature: tpl.temperature,
        max_tokens: tpl.max_tokens,
        allow_thinking: tpl.allow_thinking,
        output_schema_version: tpl.output_schema_version,
      });
      notifications.show({
        color: 'teal',
        message: t('templates.cloneSuccess', { templateId: tpl.template_id }),
      });
      await fetchPromptsStore(activeBotId, includeArchived);
      setActiveTab('versions');
      if (created?.id) {
        navigate(`/llm/prompts/${encodeURIComponent(created.id)}`);
      }
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setCloningTemplateId(null);
    }
  };

  const fallbackBoundRolesByPromptId = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const b of bindings) {
      if (!b.enabled || !b.prompt_version_id) {
        continue;
      }
      const label = `${b.quant_strategy}:${b.role}`;
      const list = map.get(b.prompt_version_id) ?? [];
      if (!list.includes(label)) {
        list.push(label);
      }
      map.set(b.prompt_version_id, list);
    }
    return map;
  }, [bindings]);

  const resolveEffectiveBoundRoles = useCallback(
    (prompt: PromptVersionOut): string[] => {
      const fromBackend = prompt.bound_roles ?? [];
      const fromBindings = fallbackBoundRolesByPromptId.get(prompt.id) ?? [];
      if (fromBackend.length === 0) {
        return fromBindings;
      }
      if (fromBindings.length === 0) {
        return fromBackend;
      }
      return Array.from(new Set([...fromBackend, ...fromBindings]));
    },
    [fallbackBoundRolesByPromptId],
  );

  const deleteModalProps = useMemo(() => {
    if (!deleteTarget) {
      return null;
    }
    const name = `${deleteTarget.profile}@${deleteTarget.version}`;
    const boundRoles = resolveEffectiveBoundRoles(deleteTarget);
    const auditCnt = deleteTarget.audit_log_count ?? 0;
    const evalCnt = deleteTarget.eval_run_count ?? 0;

    if (boundRoles.length > 0 || deleteTarget.is_active) {
      return {
        mode: 'blocked' as const,
        targetName: name,
        title: t('prompts.deleteModal.blockedTitle'),
        description: t('prompts.deleteModal.blockedDesc'),
        warningText:
          boundRoles.length > 0
            ? t('prompts.deleteModal.boundList', { bindings: boundRoles.join(', ') })
            : t('prompts.deleteModal.activeBlocked'),
        confirmLabel: t('common.delete'),
      };
    }

    if (auditCnt > 0 || evalCnt > 0) {
      return {
        mode: 'archive' as const,
        targetName: name,
        title: t('prompts.deleteModal.archiveTitle'),
        description: t('prompts.deleteModal.archiveDesc'),
        warningText: t('prompts.deleteModal.archiveImpact', {
          auditCount: auditCnt,
          evalCount: evalCnt,
        }),
        confirmLabel: t('prompts.deleteModal.archiveConfirm'),
      };
    }

    return {
      mode: 'delete' as const,
      targetName: name,
      title: t('prompts.deleteModal.deleteTitle'),
      description: t('prompts.deleteModal.deleteDesc'),
      warningText: undefined,
      confirmLabel: t('prompts.deleteModal.deleteConfirm'),
    };
  }, [deleteTarget, resolveEffectiveBoundRoles, t]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  return (
    <Stack gap="lg" miw={0} data-testid="llm-prompts-page">
      <LlmPageHeader
        title={t('prompts.title')}
        actions={
          <>
            <Button
              type="button"
              size="xs"
              variant="default"
              leftSection={<IconRefresh size={14} />}
              loading={loading}
              onClick={() => void loadData()}
            >
              {t('common.refresh')}
            </Button>
            <Button
              type="button"
              size="xs"
              leftSection={<IconPlus size={14} />}
              onClick={() => openCreateModal(null)}
              data-testid="open-create-prompt-btn"
            >
              {t('prompts.addButton')}
            </Button>
          </>
        }
      />

      {error ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error}</Text>
        </Alert>
      ) : null}

      <Tabs
        value={activeTab}
        onChange={(v) => setActiveTab(v ?? 'versions')}
        data-testid="prompts-tabs"
      >
        <Tabs.List>
          <Tabs.Tab value="versions" data-testid="prompts-tab-versions">
            {t('templates.tabVersions')} ({filteredPrompts.length})
          </Tabs.Tab>
          <Tabs.Tab value="bindings" data-testid="prompts-tab-bindings">
            {t('bindings.title')} ({bindings.filter((b) => b.enabled).length})
          </Tabs.Tab>
          <Tabs.Tab value="templates" data-testid="prompts-tab-templates">
            {t('templates.tabTemplates')} ({templates.length})
          </Tabs.Tab>
        </Tabs.List>

        {/* Tab 1: Prompt Version List */}
        <Tabs.Panel value="versions" pt="md">
          <Stack gap="md" miw={0}>
            <Group justify="space-between" align="center" wrap="wrap" gap="sm">
              <Group gap="sm" wrap="wrap" style={{ flex: 1, minWidth: 240 }}>
                <TextInput
                  size="xs"
                  placeholder={t('prompts.searchPlaceholder')}
                  leftSection={<IconSearch size={14} />}
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.currentTarget.value)}
                  style={{ flex: 1, minWidth: 200, maxWidth: 320 }}
                  data-testid="prompt-search-input"
                />
                <SegmentedControl
                  size="xs"
                  value={roleFilter}
                  onChange={(v) =>
                    setRoleFilter(v === 'reviewer' || v === 'critic' ? v : 'all')
                  }
                  data={[
                    { value: 'all', label: t('common.all') },
                    { value: 'reviewer', label: t('roles.reviewer') },
                    { value: 'critic', label: t('roles.critic') },
                  ]}
                  data-testid="prompt-role-filter"
                />
              </Group>

              <Switch
                size="xs"
                label={t('prompts.showArchivedLabel')}
                checked={includeArchived}
                onChange={(e) => setIncludeArchived(e.currentTarget.checked)}
                data-testid="prompt-show-archived-switch"
              />
            </Group>

            <Paper withBorder radius="md">
              {showSkeleton ? (
                <Stack gap="xs" p="md">
                  <Skeleton height={38} />
                  <Skeleton height={38} />
                  <Skeleton height={38} />
                </Stack>
              ) : filteredPrompts.length === 0 ? (
                <Stack align="center" gap="sm" py="xl" px="md">
                  <Text size="sm" c="dimmed">
                    {t('prompts.empty')}
                  </Text>
                  <Button
                    type="button"
                    size="xs"
                    variant="light"
                    leftSection={<IconPlus size={14} />}
                    onClick={() => openCreateModal(null)}
                  >
                    {t('prompts.addButton')}
                  </Button>
                </Stack>
              ) : (
                <Table.ScrollContainer minWidth={720}>
                  <Table highlightOnHover verticalSpacing="sm" horizontalSpacing="md">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('prompts.columns.version')}</Table.Th>
                        <Table.Th>{t('prompts.columns.role')}</Table.Th>
                        <Table.Th>{t('prompts.columns.binding')}</Table.Th>
                        <Table.Th>{t('prompts.columns.hash')}</Table.Th>
                        <Table.Th>{t('prompts.columns.createdAt')}</Table.Th>
                        <Table.Th ta="right">{t('prompts.columns.actions')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {filteredPrompts.map((prompt) => {
                        const boundRoles = resolveEffectiveBoundRoles(prompt);
                        const isBound = boundRoles.length > 0 || prompt.is_active;
                        const detailPath = `/llm/prompts/${encodeURIComponent(prompt.id)}`;

                        return (
                          <Table.Tr
                            key={prompt.id}
                            data-testid={`prompt-row-${prompt.id}`}
                            style={{ cursor: 'pointer' }}
                            onClick={() => navigate(detailPath)}
                          >
                            <Table.Td>
                              <Group gap="xs" wrap="nowrap">
                                <Anchor
                                  size="sm"
                                  fw={600}
                                  href={detailPath}
                                  onClick={(e) => {
                                    e.preventDefault();
                                    e.stopPropagation();
                                    navigate(detailPath);
                                  }}
                                >
                                  {prompt.profile}@{prompt.version}
                                </Anchor>
                                {prompt.is_archived ? (
                                  <Badge size="xs" variant="outline" color="gray">
                                    {t('prompts.archivedBadge')}
                                  </Badge>
                                ) : null}
                              </Group>
                            </Table.Td>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="light"
                                color={prompt.role === 'critic' ? 'violet' : 'blue'}
                              >
                                {t(`roles.${prompt.role ?? 'reviewer'}`, {
                                  defaultValue: prompt.role ?? 'reviewer',
                                })}
                              </Badge>
                            </Table.Td>
                            <Table.Td>
                              {boundRoles.length > 0 ? (
                                <Group gap={4} wrap="wrap">
                                  {boundRoles.map((label) => (
                                    <Badge
                                      key={label}
                                      size="xs"
                                      variant="light"
                                      color="teal"
                                    >
                                      {label}
                                    </Badge>
                                  ))}
                                </Group>
                              ) : (
                                <Text size="xs" c="dimmed">
                                  {t('providers.unbound')}
                                </Text>
                              )}
                            </Table.Td>
                            <Table.Td onClick={(e) => e.stopPropagation()}>
                              <Group gap={4} wrap="nowrap">
                                <Code>{shortHash(prompt.prompt_hash, 8)}</Code>
                                <CopyButton value={prompt.prompt_hash} timeout={1500}>
                                  {({ copied, copy }) => (
                                    <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                                      <ActionIcon
                                        size="xs"
                                        variant="subtle"
                                        color="gray"
                                        onClick={copy}
                                        aria-label={t('common.copy')}
                                      >
                                        {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                                      </ActionIcon>
                                    </Tooltip>
                                  )}
                                </CopyButton>
                              </Group>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" c="dimmed" ff="monospace">
                                {formatUtcTimestamp(prompt.created_at)}
                              </Text>
                            </Table.Td>
                            <Table.Td onClick={(e) => e.stopPropagation()}>
                              <Group gap={4} justify="flex-end" wrap="nowrap">
                                <Tooltip label={t('common.viewDetail')}>
                                  <ActionIcon
                                    size="sm"
                                    variant="subtle"
                                    aria-label={t('common.viewDetail')}
                                    onClick={() => navigate(detailPath)}
                                    data-testid={`view-prompt-${prompt.id}`}
                                  >
                                    <IconEye size={14} />
                                  </ActionIcon>
                                </Tooltip>
                                {currentStrategy && !prompt.is_archived ? (
                                  <Tooltip label={t('bindings.bindButton')}>
                                    <ActionIcon
                                      size="sm"
                                      variant="subtle"
                                      color="teal"
                                      aria-label={t('bindings.bindButton')}
                                      onClick={() =>
                                        openBindModal(prompt.role ?? 'reviewer', prompt)
                                      }
                                      data-testid={`bind-prompt-${prompt.id}`}
                                    >
                                      <IconLink size={14} />
                                    </ActionIcon>
                                  </Tooltip>
                                ) : null}
                                <Tooltip label={t('prompts.forkButton')}>
                                  <ActionIcon
                                    size="sm"
                                    variant="subtle"
                                    color="gray"
                                    aria-label={t('prompts.forkButton')}
                                    onClick={() => openCreateModal(prompt)}
                                    data-testid={`fork-prompt-${prompt.id}`}
                                  >
                                    <IconGitFork size={14} />
                                  </ActionIcon>
                                </Tooltip>
                                <Tooltip
                                  label={
                                    isBound
                                      ? t('prompts.deleteInUseTooltip')
                                      : t('common.delete')
                                  }
                                >
                                  <ActionIcon
                                    size="sm"
                                    variant="subtle"
                                    color="red"
                                    aria-label={t('common.delete')}
                                    onClick={() => setDeleteTarget(prompt)}
                                    data-testid={`delete-prompt-${prompt.id}`}
                                  >
                                    <IconTrash size={14} />
                                  </ActionIcon>
                                </Tooltip>
                              </Group>
                            </Table.Td>
                          </Table.Tr>
                        );
                      })}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              )}
            </Paper>
          </Stack>
        </Tabs.Panel>

        {/* Tab 2: 2D Strategy Bindings */}
        <Tabs.Panel value="bindings" pt="md" data-testid="strategy-bindings-panel">
          <Stack gap="md" miw={0}>
            <Group justify="space-between" align="center" wrap="wrap" gap="sm">
              <Group gap="xs" wrap="wrap">
                {needsStrategySelector ? (
                  <Select
                    size="xs"
                    w={220}
                    aria-label={t('preflight.strategyLabel')}
                    placeholder={t('preflight.strategyPlaceholder')}
                    data={strategyOptions}
                    value={currentStrategy}
                    onChange={(val) => {
                      setSelectedStrategy(activeBotId, val);
                      void fetchStatusStore(activeBotId, val);
                      void fetchBindingsStore(activeBotId, val);
                    }}
                    searchable
                    clearable
                    data-testid="bindings-strategy-select"
                  />
                ) : currentStrategy ? (
                  <Badge size="sm" variant="outline" color="blue" ff="monospace" tt="none">
                    {currentStrategy}
                  </Badge>
                ) : null}

                {bindingsMeta?.heterogeneity_status ? (
                  <Badge
                    size="xs"
                    variant="light"
                    color={
                      bindingsMeta.heterogeneity_status === 'heterogeneous'
                        ? 'green'
                        : bindingsMeta.heterogeneity_status === 'blocked'
                          ? 'red'
                          : bindingsMeta.heterogeneity_status === 'same_model_diff_prompt'
                            ? 'yellow'
                            : 'gray'
                    }
                  >
                    {t(`preflight.heterogeneity.${bindingsMeta.heterogeneity_status}`, {
                      defaultValue: bindingsMeta.heterogeneity_status,
                    })}
                  </Badge>
                ) : null}
              </Group>
            </Group>

            <Paper withBorder radius="md">
              {!currentStrategy ? (
                <Text size="sm" c="dimmed" ta="center" py="xl">
                  {t('bindings.selectStrategyHint')}
                </Text>
              ) : (
                <Table.ScrollContainer minWidth={640}>
                  <Table highlightOnHover verticalSpacing="sm" horizontalSpacing="md">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('bindings.roleCol')}</Table.Th>
                        <Table.Th>{t('bindings.promptCol')}</Table.Th>
                        <Table.Th>{t('bindings.providerCol')}</Table.Th>
                        <Table.Th>{t('bindings.certCol')}</Table.Th>
                        <Table.Th ta="right">{t('bindings.actionsCol')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {ROLES.map((role) => {
                        const binding = bindingByRole.get(role);
                        const prompt = binding
                          ? promptById.get(binding.prompt_version_id)
                          : undefined;
                        const provider = binding
                          ? providerById.get(binding.provider_id)
                          : undefined;
                        const cert = resolveCertificateBadge(binding?.certificate_status, t);

                        return (
                          <Table.Tr key={role} data-testid={`binding-row-${role}`}>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="light"
                                color={role === 'reviewer' ? 'blue' : 'violet'}
                              >
                                {t(`roles.${role}`)}
                              </Badge>
                            </Table.Td>
                            <Table.Td>
                              {binding ? (
                                <Anchor
                                  size="xs"
                                  fw={600}
                                  ff="monospace"
                                  href={`/llm/prompts/${encodeURIComponent(binding.prompt_version_id)}`}
                                  onClick={(e) => {
                                    e.preventDefault();
                                    navigate(
                                      `/llm/prompts/${encodeURIComponent(binding.prompt_version_id)}`,
                                    );
                                  }}
                                >
                                  {prompt
                                    ? `${prompt.profile}@${prompt.version}`
                                    : shortHash(binding.prompt_version_id, 10)}
                                </Anchor>
                              ) : (
                                <Text size="xs" c="dimmed">
                                  —
                                </Text>
                              )}
                            </Table.Td>
                            <Table.Td>
                              {binding ? (
                                <Group gap={6} wrap="wrap">
                                  <Anchor
                                    size="xs"
                                    ff="monospace"
                                    href={`/llm/providers/${encodeURIComponent(binding.provider_id)}`}
                                    onClick={(e) => {
                                      e.preventDefault();
                                      navigate(
                                        `/llm/providers/${encodeURIComponent(binding.provider_id)}`,
                                      );
                                    }}
                                  >
                                    {provider
                                      ? `${provider.name} (${provider.model})`
                                      : binding.provider_id}
                                  </Anchor>
                                  {provider && isProviderUnhealthy(provider) ? (
                                    <Tooltip
                                      label={
                                        provider.last_error_detail ||
                                        provider.last_error_class ||
                                        t('providers.unhealthyDefaultReason')
                                      }
                                    >
                                      <Badge
                                        size="xs"
                                        variant="filled"
                                        color={circuitBadgeColor(provider.circuit_state)}
                                        data-testid={`binding-provider-unhealthy-${role}`}
                                      >
                                        {formatCircuitLabel(provider.circuit_state, t)}
                                      </Badge>
                                    </Tooltip>
                                  ) : null}
                                </Group>
                              ) : (
                                <Text size="xs" c="dimmed">
                                  —
                                </Text>
                              )}
                            </Table.Td>
                            <Table.Td>
                              {binding ? (
                                <Badge
                                  size="xs"
                                  color={cert.color}
                                  variant={
                                    binding.certificate_status === 'legacy_migrated' ||
                                    binding.certificate_status === 'cold_start_override'
                                      ? 'filled'
                                      : 'light'
                                  }
                                  data-testid={`binding-cert-${role}`}
                                >
                                  {cert.label}
                                </Badge>
                              ) : (
                                <Text size="xs" c="dimmed">
                                  —
                                </Text>
                              )}
                            </Table.Td>
                            <Table.Td ta="right">
                              <Button
                                type="button"
                                size="compact-xs"
                                variant="light"
                                color="teal"
                                leftSection={<IconLink size={12} />}
                                onClick={() => openBindModal(role)}
                                data-testid={`bind-role-${role}`}
                              >
                                {t('bindings.bindButton')}
                              </Button>
                            </Table.Td>
                          </Table.Tr>
                        );
                      })}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              )}
            </Paper>
          </Stack>
        </Tabs.Panel>

        {/* Tab 3: Starter Templates */}
        <Tabs.Panel value="templates" pt="md" data-testid="starter-templates-panel">
          {templates.length === 0 ? (
            <Paper withBorder radius="md" p="xl">
              <Text size="sm" c="dimmed" ta="center">
                {t('templates.empty')}
              </Text>
            </Paper>
          ) : (
            <SimpleGrid cols={{ base: 1, md: 2 }} spacing="md">
              {templates.map((tpl) => {
                const localizedTitle = t(`templates.items.${tpl.template_id}.title`, {
                  defaultValue: tpl.template_id,
                });
                const localizedSummary = t(`templates.items.${tpl.template_id}.summary`, {
                  defaultValue: tpl.profile,
                });

                return (
                  <Paper
                    key={tpl.template_id}
                    withBorder
                    radius="md"
                    p="md"
                    data-testid={`starter-template-${tpl.template_id}`}
                  >
                    <Stack gap="sm" miw={0}>
                      <Group justify="space-between" align="flex-start" wrap="nowrap" gap="sm">
                        <Stack gap={2} miw={0}>
                          <Group gap="xs" wrap="wrap">
                            <Text size="sm" fw={600}>
                              {localizedTitle}
                            </Text>
                            <Badge
                              size="xs"
                              variant="light"
                              color={tpl.role === 'critic' ? 'violet' : 'blue'}
                            >
                              {t(`roles.${tpl.role}`, { defaultValue: tpl.role })}
                            </Badge>
                          </Group>
                          <Text size="xs" c="dimmed">
                            {localizedSummary}
                          </Text>
                        </Stack>
                        <Group gap={6} wrap="nowrap">
                          <Button
                            type="button"
                            size="xs"
                            variant="default"
                            onClick={() => setInspectTemplate(tpl)}
                          >
                            {t('common.viewDetail')}
                          </Button>
                          <Button
                            type="button"
                            size="xs"
                            variant="light"
                            color="teal"
                            loading={cloningTemplateId === tpl.template_id}
                            onClick={() => void handleCloneTemplate(tpl)}
                            data-testid={`clone-template-${tpl.template_id}`}
                          >
                            {t('templates.cloneButton')}
                          </Button>
                        </Group>
                      </Group>

                      <Text size="xs" c="dimmed" ff="monospace">
                        T={tpl.temperature} · {tpl.max_tokens} tok · {tpl.required_vars.length}{' '}
                        vars
                      </Text>
                    </Stack>
                  </Paper>
                );
              })}
            </SimpleGrid>
          )}
        </Tabs.Panel>
      </Tabs>

      {/* Create / Fork Prompt Modal */}
      <PromptFormModal
        opened={createModalOpen}
        onClose={() => setCreateModalOpen(false)}
        botId={activeBotId}
        basePrompt={forkSource}
        onCreated={(created, openDetail) => {
          void fetchPromptsStore(activeBotId, includeArchived);
          if (openDetail) {
            navigate(`/llm/prompts/${encodeURIComponent(created.id)}`);
          }
        }}
      />

      {/* Delete / Archive Prompt Confirm Modal */}
      {deleteModalProps ? (
        <LlmDeleteConfirmModal
          opened={deleteTarget !== null}
          onClose={() => setDeleteTarget(null)}
          title={deleteModalProps.title}
          targetName={deleteModalProps.targetName}
          description={deleteModalProps.description}
          warningText={deleteModalProps.warningText}
          confirmLabel={deleteModalProps.confirmLabel}
          cancelLabel={t('common.cancel')}
          mode={deleteModalProps.mode}
          loading={deleting}
          onConfirm={handleConfirmDelete}
          testId="prompt-delete-modal"
        />
      ) : null}

      {/* 2D Strategy Binding Modal */}
      <StrategyBindingModal
        opened={bindModalOpen}
        onClose={() => setBindModalOpen(false)}
        botId={activeBotId}
        strategy={currentStrategy}
        role={bindRole}
        prompts={prompts}
        providers={providers}
        existingBinding={bindingByRole.get(bindRole) ?? null}
        prefillPrompt={bindPrefillPrompt}
        coldStartStatus={bindingsMeta?.cold_start_status ?? null}
        onSaved={() => void fetchPromptsStore(activeBotId, includeArchived)}
      />

      {/* Starter Template Read-Only Preview Modal */}
      <Modal
        opened={inspectTemplate !== null}
        onClose={() => setInspectTemplate(null)}
        centered
        size="xl"
        title={
          <Text fw={600} size="md">
            {inspectTemplate
              ? t(`templates.items.${inspectTemplate.template_id}.title`, {
                  defaultValue: inspectTemplate.template_id,
                })
              : ''}
          </Text>
        }
      >
        {inspectTemplate ? (
          <Stack gap="md">
            <Stack gap={4}>
              <Text size="xs" fw={600} c="dimmed">
                {t('prompts.form.systemLabel')}
              </Text>
              <ScrollArea.Autosize mah={240}>
                <Code block>{inspectTemplate.system_template}</Code>
              </ScrollArea.Autosize>
            </Stack>
            <Stack gap={4}>
              <Text size="xs" fw={600} c="dimmed">
                {t('prompts.form.userLabel')}
              </Text>
              <ScrollArea.Autosize mah={280}>
                <Code block>{inspectTemplate.user_template}</Code>
              </ScrollArea.Autosize>
            </Stack>
            <Group justify="flex-end" gap="xs">
              <Button type="button" variant="default" onClick={() => setInspectTemplate(null)}>
                {t('common.close')}
              </Button>
              <Button
                type="button"
                color="teal"
                loading={cloningTemplateId === inspectTemplate.template_id}
                onClick={() => {
                  const target = inspectTemplate;
                  setInspectTemplate(null);
                  void handleCloneTemplate(target);
                }}
              >
                {t('templates.cloneButton')}
              </Button>
            </Group>
          </Stack>
        ) : null}
      </Modal>
    </Stack>
  );
}
