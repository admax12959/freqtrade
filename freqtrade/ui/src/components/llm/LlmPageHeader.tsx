import type { ReactNode } from 'react';
import { Anchor, Breadcrumbs, Group, Stack, Text, Title } from '@mantine/core';
import { IconArrowLeft } from '@tabler/icons-react';
import { useNavigate } from 'react-router-dom';

export interface LlmBreadcrumbItem {
  label: string;
  to?: string;
}

export interface LlmPageHeaderProps {
  title: string;
  subtitle?: ReactNode;
  badges?: ReactNode;
  actions?: ReactNode;
  breadcrumbs?: LlmBreadcrumbItem[];
  backTo?: string;
  backLabel?: string;
}

export function LlmPageHeader({
  title,
  subtitle,
  badges,
  actions,
  breadcrumbs,
  backTo,
  backLabel,
}: LlmPageHeaderProps) {
  const navigate = useNavigate();

  return (
    <Stack gap={6} miw={0}>
      {breadcrumbs && breadcrumbs.length > 0 ? (
        <Breadcrumbs separator="/" fz="xs">
          {breadcrumbs.map((crumb, idx) =>
            crumb.to ? (
              <Anchor
                key={`${crumb.label}-${idx}`}
                size="xs"
                c="dimmed"
                onClick={(e) => {
                  e.preventDefault();
                  navigate(crumb.to!);
                }}
                href={crumb.to}
              >
                {crumb.label}
              </Anchor>
            ) : (
              <Text key={`${crumb.label}-${idx}`} size="xs" c="dimmed">
                {crumb.label}
              </Text>
            ),
          )}
        </Breadcrumbs>
      ) : backTo ? (
        <Group gap={4}>
          <Anchor
            size="xs"
            c="dimmed"
            href={backTo}
            onClick={(e) => {
              e.preventDefault();
              navigate(backTo);
            }}
          >
            <Group gap={4} wrap="nowrap">
              <IconArrowLeft size={13} />
              <span>{backLabel ?? backTo}</span>
            </Group>
          </Anchor>
        </Group>
      ) : null}

      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm" miw={0}>
        <Stack gap={4} miw={0} style={{ flex: 1 }}>
          <Group gap="xs" align="center" wrap="wrap" miw={0}>
            <Title order={3} style={{ lineHeight: 1.25 }}>
              {title}
            </Title>
            {badges}
          </Group>
          {subtitle ? (
            typeof subtitle === 'string' ? (
              <Text size="sm" c="dimmed">
                {subtitle}
              </Text>
            ) : (
              subtitle
            )
          ) : null}
        </Stack>

        {actions ? (
          <Group gap="xs" wrap="wrap" align="center">
            {actions}
          </Group>
        ) : null}
      </Group>
    </Stack>
  );
}
