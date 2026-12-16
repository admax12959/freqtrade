import { describe, expect, it } from 'vitest';
import { REWRITE_CHECKLIST } from '../../REWRITE_CHECKLIST';

interface FsLike {
  existsSync: (p: string) => boolean;
  readFileSync: (p: string, encoding: 'utf8') => string;
  readdirSync: (
    p: string,
    opts: { withFileTypes: true },
  ) => Array<{ name: string; isDirectory: () => boolean; isFile: () => boolean }>;
}

interface PathLike {
  resolve: (...segments: string[]) => string;
  join: (...segments: string[]) => string;
  extname: (p: string) => string;
}

async function getNodeTools(): Promise<{ fs: FsLike; path: PathLike; uiRoot: string; repoRoot: string }> {
  const fsSpec = 'node:' + 'fs';
  const pathSpec = 'node:' + 'path';
  const fs = (await import(/* @vite-ignore */ fsSpec)) as FsLike;
  const path = (await import(/* @vite-ignore */ pathSpec)) as PathLike;
  const rawDir = decodeURIComponent(new URL('../..', import.meta.url).pathname);
  const uiRoot = rawDir.replace(/^\/@fs/, '').replace(/\/$/, '');
  const repoRoot = path.resolve(uiRoot, '../..');
  return { fs, path, uiRoot, repoRoot };
}

function walkFiles(fs: FsLike, path: PathLike, dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walkFiles(fs, path, full));
    } else if (entry.isFile()) {
      out.push(full);
    }
  }
  return out;
}

describe('REWRITE_CHECKLIST & Zero-Legacy Hygiene Verification', () => {
  it('validates all routes, pages, entrypoints, WS topics, and 12 principles in REWRITE_CHECKLIST.ts', async () => {
    const { fs, path, uiRoot } = await getNodeTools();

    const expectedRoutes = [
      '/login',
      '/',
      '/trade',
      '/charts',
      '/backtest',
      '/llm/providers',
      '/llm/prompts',
      '/llm/logs',
      '/llm/eval',
      '/logs',
      '/notifications',
      '/settings',
    ];
    const checklistRoutes = REWRITE_CHECKLIST.pages.map((p) => p.route);
    for (const route of expectedRoutes) {
      expect(checklistRoutes).toContain(route);
    }

    const routesSource = fs.readFileSync(path.join(uiRoot, 'src/routes.tsx'), 'utf8');
    for (const page of REWRITE_CHECKLIST.pages) {
      expect(routesSource).toContain(`path="${page.route}"`);
      expect(fs.existsSync(path.join(uiRoot, page.entrypoint))).toBe(true);
    }

    expect(REWRITE_CHECKLIST.principles12).toHaveLength(12);
    const ids = REWRITE_CHECKLIST.principles12.map((p) => p.id);
    expect(ids).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
    for (const principle of REWRITE_CHECKLIST.principles12) {
      expect(fs.existsSync(path.join(uiRoot, principle.module))).toBe(true);
    }

    expect(REWRITE_CHECKLIST.wsTopics).toContain('analyzed_df');
    expect(REWRITE_CHECKLIST.wsTopics).toContain('whitelist');
    expect(REWRITE_CHECKLIST.wsTopics.length).toBeGreaterThanOrEqual(17);

    // Verify core REST endpoints in freqtradeApi.ts and llmApi.ts
    const ftApiSrc = fs.readFileSync(path.join(uiRoot, 'src/core/api/freqtradeApi.ts'), 'utf8');
    const llmApiSrc = fs.readFileSync(path.join(uiRoot, 'src/core/api/llmApi.ts'), 'utf8');
    for (const ep of [
      '/ui_version',
      '/show_config',
      '/status',
      '/trades',
      '/forceenter',
      '/forceexit',
      '/locks',
      '/pair_candles',
      '/pair_history',
      '/backtest',
      '/logs',
    ]) {
      expect(ftApiSrc).toContain(ep);
    }
    for (const ep of [
      '/llm/providers',
      '/llm/prompts',
      '/llm/logs',
      '/llm/status',
      '/llm/eval/live-attribution',
      '/llm/eval/runs',
    ]) {
      expect(llmApiSrc).toContain(ep);
    }
  });

  it('verifies ZERO .css or .json files and ZERO XSS / forbidden imports in freqtrade/ui/src/', async () => {
    const { fs, path, uiRoot } = await getNodeTools();
    const srcDir = path.join(uiRoot, 'src');
    const allFiles = walkFiles(fs, path, srcDir);

    const cssOrJson = allFiles.filter((f) => {
      const ext = path.extname(f).toLowerCase();
      return ext === '.css' || ext === '.json';
    });
    expect(cssOrJson).toEqual([]);

    const codeFiles = allFiles.filter((f) =>
      ['.ts', '.tsx', '.js', '.jsx'].includes(path.extname(f).toLowerCase()),
    );
    expect(codeFiles.length).toBeGreaterThan(0);

    // Dynamically constructed to avoid self-matching static source scanners
    const forbiddenPatterns = [
      ['dangerously', 'SetInnerHTML'].join(''),
      ['.', 'innerHTML'].join(''),
      ['ev', 'al('].join(''),
      ["from '", 'an', 'td', "'"].join(''),
      ['from "', 'an', 'td', '"'].join(''),
      ['@tan', 'stack/react-query'].join(''),
      ['@tan', 'stack/react-table'].join(''),
    ];

    for (const file of codeFiles) {
      const content = fs.readFileSync(file, 'utf8');
      for (const pat of forbiddenPatterns) {
        expect(content.includes(pat), `Forbidden pattern "${pat}" found in ${file}`).toBe(false);
      }
    }
  });

  it('verifies ZERO antd or @tanstack/* packages in package.json and ZERO legacy UI paths on disk', async () => {
    const { fs, path, uiRoot, repoRoot } = await getNodeTools();

    const pkg = JSON.parse(fs.readFileSync(path.join(uiRoot, 'package.json'), 'utf8')) as {
      dependencies?: Record<string, string>;
      devDependencies?: Record<string, string>;
    };
    const allDeps = [
      ...Object.keys(pkg.dependencies ?? {}),
      ...Object.keys(pkg.devDependencies ?? {}),
    ];

    const forbiddenPrefix = ['@tan', 'stack/'].join('');
    const forbiddenExact = ['an', 'td'].join('');
    const badDeps = allDeps.filter((d) => d === forbiddenExact || d.startsWith(forbiddenPrefix));
    expect(badDeps).toEqual([]);

    for (const legacyRel of REWRITE_CHECKLIST.legacyPathsMustNotExist) {
      expect(
        fs.existsSync(path.join(repoRoot, legacyRel)),
        `Legacy UI path still exists: ${legacyRel}`,
      ).toBe(false);
    }
  });
});
