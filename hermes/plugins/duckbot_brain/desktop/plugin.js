// Duck-Memory. Browser for built-in memory, sessions, and the DuckBot brain.
// Built-in memory + sessions are read-only; the brain tab (shown only when the
// active profile uses the duckbot-brain provider) adds one write — remember —
// through the brain's own write path, never by opening its stores.
// Plain disk-plugin ESM; React and the UI kit are supplied by Desktop.
import { host, useValue, useQuery, useMutation, queryClient, usePluginI18n,
  Button, SearchField, Textarea, EmptyState, ErrorState, Skeleton,
  ROUTES_AREA, SIDEBAR_NAV_AREA, PALETTE_AREA } from '@hermes/plugin-sdk';
import { useEffect, useState } from 'react';
import { jsx, jsxs } from 'react/jsx-runtime';

const ID = 'memory-sidebar';
const PATH = '/memory-sidebar';
const root = [ID, 'desktop'];
// Read-only caps so one tab never pulls an unbounded page.
const MEMORY_LIMIT = 200;
const SESSION_LIMIT = 50;
const BRAIN_TIERS = ['working', 'episodic', 'semantic', 'procedural'];
// Host locale ids and fallback are owned by Desktop: zh is Simplified Chinese.
// Every leaf is a string or positional interpolator (PluginLocaleBundles).
const locales = {
  en: {
    title: 'Duck-Memory', open: 'Open Duck-Memory', sections: 'Duck-Memory sections',
    description: 'Read-only view of persistent memory and session history for this profile, plus the DuckBot brain when the profile uses it.',
    tabs: { overview: 'Overview', memory: 'Built-in memory', sessions: 'Sessions', brain: 'Brain', settings: 'Settings' },
    memoryDesc: 'Built-in file memory (MEMORY.md / USER.md).',
    retry: 'Retry', loading: 'Loading…', unavailable: 'Duck-Memory unavailable',
    readError: 'Could not read memory data. Check the gateway connection and retry.',
    searchMemory: 'Search memory entries', searchSessions: 'Search sessions',
    stores: 'Store', storeAll: 'All', storeMemory: 'MEMORY.md', storeUser: 'USER.md',
    statEntries: 'Memory entries', statChars: 'Memory chars', statSessions: 'Sessions',
    statProvider: 'Active provider', none: 'None',
    recentSessions: 'Recent sessions', generated: 'Data generated at',
    entryCount: count => count + ' ' + (count === 1 ? 'entry' : 'entries'),
    noEntries: 'No memory entries.', noMatches: 'No entries match your search.',
    noSessions: 'No sessions yet.', noSessionMatches: 'No sessions match your search.',
    messages: count => count + ' ' + (count === 1 ? 'message' : 'messages'),
    time: value => { const d = new Date(value); return value && !Number.isNaN(d.getTime()) ? d.toLocaleString('en') : 'Unknown time'; },
    source: { session: 'session', cli: 'cli', desktop: 'desktop', web: 'web', local: 'local', gui: 'gui', acp: 'acp', bot_room: 'bot room', telegram: 'telegram', discord: 'discord', slack: 'slack', whatsapp: 'whatsapp', api_server: 'api server' },
    tiers: { working: 'Working', episodic: 'Episodic', semantic: 'Semantic', procedural: 'Procedural' },
    brain: {
      sections: 'Brain sections', stats: 'Stats', search: 'Search', review: 'Review', remember: 'Remember',
      statVector: 'Vector chunks', statEntities: 'Graph entities',
      statRelationships: 'Relationships', statActive: 'Active relationships', statBlocks: 'Blocks',
      statQuarantine: 'Quarantine pending', byTier: 'Chunks by tier',
      bridgeLocal: 'Bridge: local worker', bridgeRemote: ssh => 'Bridge: daemon over ssh (' + ssh + ')',
      brainTitle: 'DuckBot brain', refresh: 'Refresh',
      updatedAgo: seconds => 'Updated ' + seconds + (seconds === 1 ? 's' : 's') + ' ago',
      copyText: 'Copy text', copied: 'Copied',
      wakeUp: 'Wake-up digest', wakeBlocks: 'blocks', wakeEntities: 'top entities',
      fsrsDue: 'FSRS due', truncated: 'Digest truncated by the wake-up deadline',
      hybrid: 'Hybrid', verbatim: 'Verbatim',
      searchPlaceholder: 'Search the brain…', verbatimPlaceholder: 'Exact substring…',
      startTyping: 'Type to search the brain.', noResults: 'No brain results.',
      score: 'score', importance: 'importance',
      matches: n => n + (n === 1 ? ' match' : ' matches'),
      reviewQueue: 'FSRS review queue', noQueue: 'Nothing due for review.',
      retrievability: 'Retrievability', urgency: 'Urgency', elapsed: 'Elapsed days',
      decay: 'Decay status', avgRetention: 'Average retention', sampled: 'Sampled chunks',
      decayedByTier: 'Decay by tier', decayed: 'Decayed', asOf: 'As of',
      rememberTitle: 'Remember something', rememberPlaceholder: 'What should the agent remember?',
      rememberSubmit: 'Remember', rememberPending: 'Remembering…',
      rememberHint: 'Stored through the brain’s quarantine-aware write path. Pick a tier.',
      tierAuto: 'Auto',
      rememberOk: label => 'Stored: ' + label,
      rememberOkTiered: label => 'Stored (' + label + ') through the brain’s quarantine-aware path.',
      charCount: count => count + ' / 20,000 characters', tooLong: 'Over the 20,000 character cap.',
      rememberRateLimited: 'Rate limited by the brain — try again shortly.',
      rememberFailed: 'The brain rejected or quarantined this write.',
      rememberError: 'Could not store that in the brain.',
      unavailable: 'Brain unavailable',
      unavailableDesc: 'The duckbot-brain worker or daemon could not be reached. Check the duckbot-rag-memory checkout and daemon, then retry.',
    },
    settings: {
      configuration: 'Configuration', preferences: 'Sidebar preferences', version: 'Version',
      profile: 'Profile', provider: 'Memory provider', repoPath: 'Brain repo', pythonPath: 'Venv python',
      daemon: 'Brain access', daemonRemote: ssh => 'Remote daemon over ssh (' + ssh + ')',
      daemonLocal: 'Local worker (no daemon ssh entry in the repo .env)',
      envOverrides: 'Environment overrides', envNone: 'None', missing: 'Not found',
      settingsFile: 'Settings file', readOnly: 'Read-only. These are resolved by the plugin — change them in the repo checkout or the profile config.',
      brainSearchK: 'Brain search hits', rememberTier: 'Default remember tier',
      memoryStore: 'Default memory store', sessionLimit: 'Sessions listed',
      autoRefresh: 'Refresh brain stats on focus', on: 'On', off: 'Off',
      save: 'Save settings', saving: 'Saving…', saved: 'Settings saved.',
      saveError: 'Could not save settings.', reset: 'Reset to defaults',
    },
  },
  zh: {
    title: 'Duck-Memory', open: '打开 Duck-Memory', sections: 'Duck-Memory 栏目',
    description: '当前配置的持久记忆与会话历史的只读视图；当配置使用 DuckBot 大脑时还会显示大脑视图。',
    tabs: { overview: '概览', memory: '内置记忆', sessions: '会话', brain: '大脑' },
    memoryDesc: '内置文件记忆（MEMORY.md / USER.md）。',
    retry: '重试', loading: '正在加载…', unavailable: 'Duck-Memory 暂不可用',
    readError: '无法读取记忆数据，请检查网关连接后重试。',
    searchMemory: '搜索记忆条目', searchSessions: '搜索会话',
    stores: '存储', storeAll: '全部', storeMemory: 'MEMORY.md', storeUser: 'USER.md',
    statEntries: '记忆条目', statChars: '记忆字符', statSessions: '会话数',
    statProvider: '当前提供方', none: '无',
    recentSessions: '最近会话', generated: '数据生成于',
    entryCount: count => count + ' 条',
    noEntries: '暂无记忆条目。', noMatches: '没有匹配搜索条件的条目。',
    noSessions: '暂无会话。', noSessionMatches: '没有匹配搜索条件的会话。',
    messages: count => count + ' 条消息',
    time: value => { const d = new Date(value); return value && !Number.isNaN(d.getTime()) ? d.toLocaleString('zh-CN') : '时间未知'; },
    source: { session: '会话', cli: '命令行', desktop: '桌面端', web: '网页端', local: '本地', gui: '图形界面', acp: 'ACP', bot_room: '机器人房间', telegram: '电报', discord: 'Discord', slack: 'Slack', whatsapp: 'WhatsApp', api_server: 'API 服务' },
    tiers: { working: '工作记忆', episodic: '情景记忆', semantic: '语义记忆', procedural: '程序记忆' },
    brain: {
      sections: '大脑栏目', stats: '统计', search: '搜索', review: '复习', remember: '记住',
      statVector: '向量块', statEntities: '图谱实体',
      statRelationships: '关系', statActive: '活跃关系', statBlocks: '区块',
      statQuarantine: '隔离待审', byTier: '各层块数',
      bridgeLocal: '桥接：本地 worker', bridgeRemote: ssh => '桥接：ssh 守护进程（' + ssh + '）',
      brainTitle: 'DuckBot 大脑', refresh: '刷新',
      updatedAgo: seconds => '已于 ' + seconds + ' 秒前更新',
      copyText: '复制文本', copied: '已复制',
      wakeUp: '唤醒摘要', wakeBlocks: '个区块', wakeEntities: '主要实体',
      fsrsDue: 'FSRS 待复习', truncated: '摘要因唤醒截止时间截断',
      hybrid: '混合', verbatim: '逐字',
      searchPlaceholder: '搜索大脑…', verbatimPlaceholder: '精确子串…',
      startTyping: '输入以搜索大脑。', noResults: '没有大脑结果。',
      score: '得分', importance: '重要度',
      matches: n => n + ' 处匹配',
      reviewQueue: 'FSRS 复习队列', noQueue: '没有需要复习的内容。',
      retrievability: '可提取性', urgency: '紧急度', elapsed: '已过天数',
      decay: '衰减状态', avgRetention: '平均保留率', sampled: '采样块',
      decayedByTier: '各层衰减', decayed: '已衰减', asOf: '截至',
      rememberTitle: '记一点东西', rememberPlaceholder: '希望智能体记住什么？',
      rememberSubmit: '记住', rememberPending: '正在记住…',
      rememberHint: '通过大脑的隔离感知写入路径存储。请选择层级。',
      tierAuto: '自动',
      rememberOk: label => '已存储：' + label,
      rememberOkTiered: label => '已存储（' + label + '），经大脑隔离感知写入路径。',
      charCount: count => count + ' / 20,000 字符', tooLong: '超过 20,000 字符上限。',
      rememberRateLimited: '大脑限流，请稍后再试。',
      rememberFailed: '大脑拒绝或隔离了这次写入。',
      rememberError: '无法存储到大脑。',
      unavailable: '大脑不可用',
      unavailableDesc: '无法连接 duckbot-brain worker 或守护进程。请检查 duckbot-rag-memory 检出与守护进程后重试。',
    },
  },
};
// Protocol tokens are display-only; unknown values and all user content stay intact.
const protocol = (t, group, value) => Object.hasOwn(locales.en[group], value) ? t(group + '.' + value) : value;
const stat = value => typeof value === 'number' ? value.toLocaleString('en') : (value ?? '—');
const pct = value => typeof value === 'number' ? Math.round(value * 100) + '%' : '—';
const brainTier = (t, tier) => (tier && Object.hasOwn(locales.en.tiers, tier)) ? t('tiers.' + tier) : (tier || '—');
// Debounce a fast-changing value (search input -> query key): typing pauses,
// not keystrokes, fire requests. The brain search relays over ssh per call.
function useDebounced(value, ms = 300) {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return debounced;
}
const action = (label, onClick, { key, ...props } = {}) => jsx(Button, {
  type: 'button', variant: 'outline', onClick, ...props, children: label,
}, key);
const Pending = () => {
  const t = usePluginI18n(ID);
  return jsx('div', { role: 'status', children: [
    t('loading'), jsx(Skeleton, { className: 'h-24 w-full' }, 'skeleton'),
  ] });
};
function StatCard({ label, value }) {
  return jsxs('div', { className: 'rounded-lg border border-(--ui-stroke-tertiary) bg-(--ui-bg-card) p-4 space-y-1', children: [
    jsx('p', { className: 'text-xs uppercase tracking-wide text-(--ui-text-tertiary)', children: label }),
    jsx('p', { className: 'text-lg font-semibold break-words', children: value }),
  ] });
}
function Failure({ error, retry, title, description }) {
  const t = usePluginI18n(ID);
  // Keep the real cause visible: a 404 (route not mounted yet) and a dead
  // gateway look identical behind the generic "Could not read memory data".
  const detail = error && error.message ? String(error.message).slice(0, 200) : '';
  const body = description || (detail ? t('readError') + ' (' + detail + ')' : t('readError'));
  return jsx('div', { role: 'alert', children: jsx(ErrorState, {
    title: title || t('unavailable'), description: body,
    children: action(t('retry'), retry),
  }) });
}
function SessionRow({ session }) {
  const t = usePluginI18n(ID);
  const parts = [protocol(t, 'source', session.source || 'session')];
  if (typeof session.message_count === 'number') parts.push(t('messages', session.message_count));
  parts.push(t('time', session.updated_at));
  return jsxs('div', { className: 'space-y-0.5', children: [
    jsx('p', { className: 'font-medium break-words', children: session.title || session.id }),
    jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: parts.join(' · ') }),
    session.snippet
      ? jsx('p', { className: 'text-xs text-(--ui-text-secondary) break-words line-clamp-2', children: session.snippet })
      : null,
  ] });
}
function Overview({ data }) {
  const t = usePluginI18n(ID);
  return jsxs('div', { className: 'space-y-5', children: [
    jsx('div', { className: 'grid grid-cols-2 sm:grid-cols-4 gap-3', children: [
      jsx(StatCard, { label: t('statEntries'), value: stat(data.memory_entries), key: 'entries' }),
      jsx(StatCard, { label: t('statChars'), value: stat(data.memory_chars), key: 'chars' }),
      jsx(StatCard, { label: t('statSessions'), value: stat(data.session_count), key: 'sessions' }),
      jsx(StatCard, { label: t('statProvider'), value: data.active_provider || t('none'), key: 'provider' }),
    ] }),
    data.brain && jsxs('section', { className: 'space-y-3', children: [
      jsx('h2', { className: 'text-base font-semibold', children: t('brain.brainTitle') }),
      jsx('div', { className: 'grid grid-cols-2 sm:grid-cols-4 gap-3', children: [
        jsx(StatCard, { label: t('brain.statVector'), value: stat(data.brain.chunks), key: 'brain-chunks' }),
        jsx(StatCard, { label: t('brain.statEntities'), value: stat(data.brain.entities), key: 'brain-entities' }),
        jsx(StatCard, { label: t('brain.statRelationships'), value: stat(data.brain.relationships), key: 'brain-rels' }),
        jsx(StatCard, { label: t('brain.statQuarantine'), value: stat(data.brain.quarantine_pending), key: 'brain-quarantine' }),
      ] }),
    ] }),
    jsx('section', { className: 'space-y-3', children: [
      jsx('h2', { className: 'text-base font-semibold', children: t('recentSessions') }),
      data.recent_sessions?.length
        ? jsx('ul', { className: 'space-y-2', children: data.recent_sessions.map((session, i) =>
            jsx('li', { className: 'rounded-lg border border-(--ui-stroke-tertiary) p-3', children:
              jsx(SessionRow, { session }) }, session.id || i)) })
        : jsx(EmptyState, { title: t('noSessions') }),
    ] }),
    data.generated_at && jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children:
      t('generated') + ' ' + t('time', data.generated_at) }),
  ] });
}
function MemoryTab({ data, search, setSearch, store, setStore }) {
  const t = usePluginI18n(ID);
  const entries = data.entries || [];
  return jsxs('div', { className: 'space-y-4', children: [
    // FIX-SPEC Fix 2: name the layer plainly — this tab is the built-in file
    // memory, not the profile's whole memory (the brain view covers the rest).
    jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: t('memoryDesc') }),
    jsx('div', { className: 'flex flex-wrap items-center gap-2', children: [
      jsx('div', { className: 'min-w-0 flex-1', children:
        jsx(SearchField, { placeholder: t('searchMemory'), 'aria-label': t('searchMemory'), value: search, onChange: setSearch }) }),
      jsx('div', { role: 'group', 'aria-label': t('stores'), className: 'flex flex-wrap gap-2', children:
        [['all', 'storeAll'], ['memory', 'storeMemory'], ['user', 'storeUser']].map(([value, label]) =>
          action(t(label), () => setStore(value), { key: value, variant: store === value ? 'secondary' : 'outline', 'aria-pressed': store === value })) }),
    ] }),
    entries.length
      ? jsxs('div', { className: 'space-y-2', children: [
          jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: t('entryCount', data.total ?? entries.length) }),
          jsx('ul', { className: 'space-y-2 max-h-[60vh] overflow-y-auto pr-1', children: entries.map((entry, i) =>
            jsx('li', { className: 'rounded-lg border border-(--ui-stroke-tertiary) p-3 space-y-1', children: [
              jsx('span', { className: 'inline-block rounded-full border border-(--ui-stroke-tertiary) px-2 py-0.5 text-[10px] uppercase tracking-wide text-(--ui-text-tertiary)',
                children: entry.store === 'user' ? 'USER.md' : 'MEMORY.md' }),
              jsx('p', { className: 'whitespace-pre-wrap break-words', children: entry.text }),
            ] }, i)) }),
        ] })
      : jsx(EmptyState, { title: search.trim() ? t('noMatches') : t('noEntries') }),
  ] });
}
function SessionsTab({ data, search, setSearch }) {
  const t = usePluginI18n(ID);
  const sessions = data.sessions || [];
  return jsxs('div', { className: 'space-y-4', children: [
    jsx(SearchField, { placeholder: t('searchSessions'), 'aria-label': t('searchSessions'), value: search, onChange: setSearch }),
    sessions.length
      ? jsx('ul', { className: 'space-y-2 max-h-[60vh] overflow-y-auto pr-1', children: sessions.map((session, i) =>
          jsx('li', { className: 'rounded-lg border border-(--ui-stroke-tertiary) p-3', children:
            jsx(SessionRow, { session }) }, session.id || i)) })
      : jsx(EmptyState, { title: search.trim() ? t('noSessionMatches') : t('noSessions') }),
  ] });
}
// -- DuckBot brain (mounted only when the profile uses duckbot-brain) --------
function BrainResultRow({ row, alwaysTier = false }) {
  const t = usePluginI18n(ID);
  const [copied, setCopied] = useState(false);
  const copyText = async () => {
    try {
      await navigator.clipboard.writeText(row.text || '');
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  const meta = [];
  if (typeof row.score === 'number') meta.push(t('brain.score') + ' ' + row.score.toFixed(2));
  if (typeof row.importance === 'number') meta.push(t('brain.importance') + ' ' + row.importance.toFixed(2));
  if (typeof row.match_count === 'number') meta.push(t('brain.matches', row.match_count));
  if (typeof row.retrievability === 'number') meta.push(t('brain.retrievability') + ' ' + pct(row.retrievability));
  if (typeof row.urgency === 'number') meta.push(t('brain.urgency') + ' ' + row.urgency.toFixed(2));
  return jsxs('div', { className: 'rounded-lg border border-(--ui-stroke-tertiary) p-3 space-y-1', children: [
    jsxs('div', { className: 'flex flex-wrap items-center gap-2', children: [
      (alwaysTier || row.tier)
        ? jsx('span', { className: 'inline-block rounded-full border border-(--ui-stroke-tertiary) px-2 py-0.5 text-[10px] uppercase tracking-wide text-(--ui-text-tertiary)',
            children: brainTier(t, row.tier) })
        : null,
      row.source_path
        ? jsx('span', { className: 'text-[10px] text-(--ui-text-tertiary) break-all', children: row.source_path })
        : null,
      jsx('div', { className: 'min-w-0 flex-1' }),
      action(copied ? t('brain.copied') : t('brain.copyText'), copyText, { key: 'copy' }),
    ] }),
    jsx('p', { className: 'whitespace-pre-wrap break-words', children: row.text }),
    meta.length ? jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: meta.join(' · ') }) : null,
  ] });
}
function BrainStatsView({ useRead, autoRefresh = true }) {
  const t = usePluginI18n(ID);
  const [freshTick, setFreshTick] = useState(0);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 15000);
    return () => clearInterval(id);
  }, []);
  // Refetch when the window regains focus (the sidebar often sits in a
  // background pane while the agent writes to the brain). Off via Settings.
  useEffect(() => {
    if (!autoRefresh || typeof document === 'undefined') return undefined;
    const onVisible = () => {
      if (document.visibilityState === 'visible') setFreshTick(tick => tick + 1);
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [autoRefresh]);
  const statsPath = freshTick ? '/brain/stats?fresh=1&tick=' + freshTick : '/brain/stats';
  const statsQ = useRead(statsPath);
  const pingQ = useRead('/brain/ping');
  const wakeQ = useRead('/brain/wake_up?k=8');
  if (statsQ.isPending) return jsx(Pending, {});
  if (statsQ.isError) return jsx(Failure, { error: statsQ.error, retry: statsQ.refetch,
    title: t('brain.unavailable'), description: t('brain.unavailableDesc') });
  const s = statsQ.data || {};
  const byTier = s.vector_by_tier || {};
  const tierTotal = BRAIN_TIERS.reduce((sum, tier) => sum + (typeof byTier[tier] === 'number' ? byTier[tier] : 0), 0);
  const updatedAt = statsQ.dataUpdatedAt || now;
  const updatedSecs = Math.max(0, Math.floor((now - updatedAt) / 1000));
  const wake = wakeQ.data || null;
  const bridge = pingQ.data || null;
  return jsxs('div', { className: 'space-y-5', children: [
    jsx('div', { className: 'grid grid-cols-2 sm:grid-cols-4 gap-3', children: [
      jsx(StatCard, { label: t('brain.statVector'), value: stat(s.vector_chunks), key: 'vector' }),
      jsx(StatCard, { label: t('brain.statEntities'), value: stat(s.graph_entities), key: 'entities' }),
      jsx(StatCard, { label: t('brain.statRelationships'), value: stat(s.graph_relationships), key: 'rels' }),
      jsx(StatCard, { label: t('brain.statBlocks'), value: stat(s.blocks), key: 'blocks' }),
    ] }),
    jsxs('div', { className: 'space-y-2', children: [
      jsx('div', { className: 'flex flex-wrap items-center gap-2', children: [
        jsx('h2', { className: 'text-base font-semibold', children: t('brain.byTier') }),
        jsx('div', { className: 'min-w-0 flex-1' }),
        jsx('span', { className: 'text-xs text-(--ui-text-tertiary)', children: t('brain.updatedAgo', updatedSecs) }),
        action(t('brain.refresh'), () => setFreshTick(tick => tick + 1), { key: 'refresh' }),
      ] }),
      jsx('ul', { className: 'space-y-2', children: BRAIN_TIERS.map(tier => {
        const count = typeof byTier[tier] === 'number' ? byTier[tier] : 0;
        const widthPct = tierTotal > 0 ? Math.round((count / tierTotal) * 100) : 0;
        return jsxs('li', { className: 'flex items-center gap-2 text-xs', children: [
          jsx('span', { className: 'w-24 shrink-0 font-medium', children: brainTier(t, tier) }),
          jsx('div', { className: 'min-w-0 flex-1 h-2 rounded-full border border-(--ui-stroke-tertiary) overflow-hidden', children:
            jsx('div', { className: 'h-full bg-(--ui-text-secondary)', style: { width: widthPct + '%' } }) }),
          jsx('span', { className: 'shrink-0 text-(--ui-text-tertiary)', children: stat(count) }),
        ] }, tier);
      }) }),
      jsxs('p', { className: 'flex flex-wrap gap-2 text-xs text-(--ui-text-tertiary)', children: [
        jsx('span', { children: t('brain.statActive') + ' ' + stat(s.graph_active_relationships) }),
        jsx('span', { children: t('brain.statQuarantine') + ' ' + stat(s.quarantine_pending) }),
      ] }),
    ] }),
    bridge && jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children:
      (bridge.bridge ? t('brain.bridgeRemote', bridge.daemon_ssh) : t('brain.bridgeLocal'))
      + (bridge.chromadb ? ' · chromadb ' + bridge.chromadb : '')
      + (typeof s.bridge_ms === 'number' ? ' · ' + s.bridge_ms + ' ms' : '') }),
    wake && jsxs('section', { className: 'space-y-3', children: [
      jsx('h2', { className: 'text-base font-semibold', children: t('brain.wakeUp') }),
      wake.memories?.length
        ? jsx('ul', { className: 'space-y-2 max-h-[40vh] overflow-y-auto pr-1', children: wake.memories.map((row, i) =>
            jsx(BrainResultRow, { row }, row.id || i)) })
        : jsx(EmptyState, { title: t('brain.noResults') }),
      jsxs('p', { className: 'text-xs text-(--ui-text-tertiary)', children: [
        t('brain.wakeBlocks') + ' ' + stat((wake.blocks || []).length) + ' · '
        + t('brain.wakeEntities') + ' ' + stat(wake.graph_summary?.entity_count) + ' · '
        + t('brain.fsrsDue') + ' ' + stat(wake.fsrs_review_queue),
        wake.wake_up_truncated ? ' · ' + t('brain.truncated') : '',
      ] }),
    ] }),
  ] });
}
function BrainSearchView({ useRead, k = 8 }) {
  const t = usePluginI18n(ID);
  const [mode, setMode] = useState('hybrid');
  const [q, setQ] = useState('');
  const trimmed = q.trim();
  // One brain request per typing pause, not per keystroke.
  const debounced = useDebounced(trimmed, 350);
  const path = mode === 'hybrid'
    ? '/brain/recall?q=' + encodeURIComponent(debounced) + '&k=' + k
    : '/brain/verbatim?needle=' + encodeURIComponent(debounced) + '&k=' + k;
  const query = useRead(path, debounced.length > 0);
  const rows = mode === 'hybrid' ? (query.data?.results || []) : (query.data?.matches || []);
  return jsxs('div', { className: 'space-y-4', children: [
    jsxs('div', { className: 'flex flex-wrap items-center gap-2', children: [
      jsx('div', { className: 'min-w-0 flex-1', children:
        jsx(SearchField, { placeholder: mode === 'hybrid' ? t('brain.searchPlaceholder') : t('brain.verbatimPlaceholder'),
          'aria-label': mode === 'hybrid' ? t('brain.searchPlaceholder') : t('brain.verbatimPlaceholder'),
          value: q, onChange: setQ }) }),
      jsx('div', { role: 'group', 'aria-label': t('brain.search'), className: 'flex gap-2', children:
        [['hybrid', 'hybrid'], ['verbatim', 'verbatim']].map(([value, key]) =>
          action(t('brain.' + key), () => setMode(value), { key: value, variant: mode === value ? 'secondary' : 'outline', 'aria-pressed': mode === value })) }),
    ] }),
    !trimmed
      ? jsx(EmptyState, { title: t('brain.startTyping') })
      : query.isPending
        ? jsx(Pending, {})
        : query.isError
          ? jsx(Failure, { error: query.error, retry: query.refetch,
              title: t('brain.unavailable'), description: t('brain.unavailableDesc') })
          : rows.length
            ? jsx('ul', { className: 'space-y-2 max-h-[60vh] overflow-y-auto pr-1', children: rows.map((row, i) =>
                jsx(BrainResultRow, { row, alwaysTier: mode === 'hybrid' }, row.id || i)) })
            : jsx(EmptyState, { title: t('brain.noResults') }),
  ] });
}
function BrainReviewView({ useRead }) {
  const t = usePluginI18n(ID);
  const fsrsQ = useRead('/brain/fsrs?k=10');
  const decayQ = useRead('/brain/decay?k=50');
  const fsrs = fsrsQ.data?.queue || [];
  const decay = decayQ.data || null;
  const byTier = decay?.by_tier || {};
  return jsxs('div', { className: 'space-y-5', children: [
    jsxs('section', { className: 'space-y-3', children: [
      jsx('h2', { className: 'text-base font-semibold', children: t('brain.reviewQueue') }),
      fsrsQ.isPending ? jsx(Pending, {})
        : fsrsQ.isError ? jsx(Failure, { error: fsrsQ.error, retry: fsrsQ.refetch,
            title: t('brain.unavailable'), description: t('brain.unavailableDesc') })
        : fsrs.length
          ? jsx('ul', { className: 'space-y-2', children: fsrs.map((item, i) => {
              const meta = [brainTier(t, item.tier)];
              if (typeof item.retrievability === 'number') meta.push(t('brain.retrievability') + ' ' + pct(item.retrievability));
              if (typeof item.urgency === 'number') meta.push(t('brain.urgency') + ' ' + item.urgency.toFixed(2));
              if (typeof item.elapsed_days === 'number') meta.push(t('brain.elapsed') + ' ' + item.elapsed_days);
              return jsxs('li', { className: 'rounded-lg border border-(--ui-stroke-tertiary) p-3 space-y-1', children: [
                jsx('p', { className: 'whitespace-pre-wrap break-words', children: item.preview || item.text || (item.chunk_id || '') }),
                jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: meta.join(' · ') }),
              ] }, item.chunk_id || i);
            }) })
          : jsx(EmptyState, { title: t('brain.noQueue') }),
    ] }),
    jsxs('section', { className: 'space-y-3', children: [
      jsx('h2', { className: 'text-base font-semibold', children: t('brain.decay') }),
      decayQ.isPending ? jsx(Pending, {})
        : decayQ.isError ? jsx(Failure, { error: decayQ.error, retry: decayQ.refetch,
            title: t('brain.unavailable'), description: t('brain.unavailableDesc') })
        : decay ? jsxs('div', { className: 'space-y-2', children: [
            jsxs('p', { className: 'text-xs text-(--ui-text-tertiary)', children:
              t('brain.avgRetention') + ' ' + pct(decay.avg_retention) + ' · '
              + t('brain.sampled') + ' ' + stat(decay.sampled_chunks)
              + (decay.as_of ? ' · ' + t('brain.asOf') + ' ' + t('time', decay.as_of) : '') }),
            Object.keys(byTier).length
              ? jsx('ul', { className: 'space-y-1', children: Object.entries(byTier).map(([tier, info]) =>
                  jsxs('li', { className: 'flex flex-wrap gap-2 text-xs', children: [
                    jsx('span', { className: 'font-medium', children: brainTier(t, tier) }),
                    jsx('span', { className: 'text-(--ui-text-tertiary)', children: stat(info?.count) }),
                    jsx('span', { className: 'text-(--ui-text-tertiary)', children: pct(info?.avg_retention) }),
                    jsx('span', { className: 'text-(--ui-text-tertiary)', children: t('brain.decayed') + ' ' + stat(info?.decayed_count) }),
                  ] }, tier)) })
              : null,
          ] })
        : jsx(EmptyState, { title: t('brain.noResults') }),
    ] }),
  ] });
}
function BrainRememberView({ post, invalidate, defaultTier }) {
  const t = usePluginI18n(ID);
  const [text, setText] = useState('');
  const initialTier = BRAIN_TIERS.includes(defaultTier) ? defaultTier : 'episodic';
  const [tier, setTier] = useState(initialTier);
  const [submittedTier, setSubmittedTier] = useState(initialTier);
  const mutation = useMutation({
    mutationFn: () => post('/brain/remember', { text: text.trim(), tier }),
    onSuccess: () => { setText(''); invalidate(); },
  });
  const result = mutation.data;
  let feedback = null;
  if (mutation.isError) {
    feedback = jsx(ErrorState, { title: t('brain.rememberError'),
      description: mutation.error?.message ? String(mutation.error.message).slice(0, 300) : undefined });
  } else if (result && result.stored) {
    const label = brainTier(t, submittedTier || result.tier) + ' · ' + (result.chunk_id || '')
      + (typeof result.duration_ms === 'number' ? ' · ' + result.duration_ms + ' ms' : '');
    feedback = jsx('p', { className: 'text-xs', children: t('brain.rememberOkTiered', label) });
  } else if (result && result.rate_limited) {
    feedback = jsx('p', { role: 'alert', className: 'text-xs', children: t('brain.rememberRateLimited') });
  } else if (result) {
    feedback = jsx('p', { role: 'alert', className: 'text-xs', children: t('brain.rememberFailed') });
  }
  return jsxs('div', { className: 'space-y-3', children: [
    jsx('h2', { className: 'text-base font-semibold', children: t('brain.rememberTitle') }),
    jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: t('brain.rememberHint') }),
    jsx(Textarea, { value: text, onChange: e => setText(e.target.value), rows: 4,
      placeholder: t('brain.rememberPlaceholder'), 'aria-label': t('brain.rememberPlaceholder') }),
    jsxs('div', { className: 'flex flex-wrap items-center gap-2', children: [
      BRAIN_TIERS.map(value => action(brainTier(t, value), () => setTier(value),
        { key: value, variant: tier === value ? 'secondary' : 'outline', 'aria-pressed': tier === value })),
      jsx('div', { className: 'min-w-0 flex-1' }),
      jsx('span', { role: text.length > 20000 ? 'alert' : undefined,
        className: 'text-xs text-(--ui-text-tertiary)',
        children: t('brain.charCount', text.length) + (text.length > 20000 ? ' · ' + t('brain.tooLong') : '') }),
      jsx(Button, { type: 'button', variant: 'secondary', disabled: !text.trim() || text.length > 20000 || mutation.isPending,
        onClick: () => { setSubmittedTier(tier); mutation.mutate(); },
        children: mutation.isPending ? t('brain.rememberPending') : t('brain.rememberSubmit') }),
    ] }),
    feedback,
  ] });
}
function SettingRow({ label, value, mono = false }) {
  return jsxs('div', { className: 'flex flex-wrap gap-2 text-xs', children: [
    jsx('span', { className: 'w-40 shrink-0 text-(--ui-text-tertiary)', children: label }),
    jsx('span', { className: (mono ? 'font-mono ' : '') + 'break-all', children: value || '—' }),
  ] });
}
function NumberField({ label, value, min, max, onChange }) {
  return jsxs('label', { className: 'flex flex-wrap items-center gap-2 text-xs', children: [
    jsx('span', { className: 'w-40 shrink-0 text-(--ui-text-tertiary)', children: label }),
    jsx('input', {
      type: 'number', min, max, value,
      onChange: e => onChange(Number(e.target.value)),
      'aria-label': label,
      className: 'w-24 rounded-md border border-(--ui-stroke-tertiary) bg-(--ui-bg-card) px-2 py-1 text-sm',
    }),
  ] });
}
function SettingsView({ data, post, invalidate }) {
  const t = usePluginI18n(ID);
  const cfg = data?.configuration || {};
  const saved = data?.settings || {};
  const [draft, setDraft] = useState(null);
  const value = draft || saved;
  const mutation = useMutation({
    mutationFn: () => post('/settings', { settings: value }),
    onSuccess: () => { setDraft(null); invalidate(); },
  });
  const set = patch => setDraft({ ...value, ...patch });
  const dirty = draft !== null;
  const envEntries = Object.entries(cfg.env || {});
  const tiers = data?.tiers || BRAIN_TIERS;
  const stores = data?.stores || ['all', 'memory', 'user'];
  const storeLabel = { all: t('storeAll'), memory: t('storeMemory'), user: t('storeUser') };
  return jsxs('div', { className: 'space-y-6', children: [
    jsxs('section', { className: 'space-y-2', children: [
      jsx('h2', { className: 'text-base font-semibold', children: t('settings.configuration') }),
      jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: t('settings.readOnly') }),
      jsx('div', { className: 'space-y-1.5 rounded-lg border border-(--ui-stroke-tertiary) p-3', children: [
        jsx(SettingRow, { label: t('settings.profile'), value: data?.profile, key: 'profile' }),
        jsx(SettingRow, { label: t('settings.provider'), value: data?.provider, key: 'provider' }),
        jsx(SettingRow, { label: t('settings.version'), value: cfg.plugin_version, key: 'version' }),
        jsx(SettingRow, { label: t('settings.repoPath'), value: cfg.repo_ok ? cfg.repo_path : t('settings.missing'), mono: true, key: 'repo' }),
        jsx(SettingRow, { label: t('settings.pythonPath'), value: cfg.python_path || t('settings.missing'), mono: true, key: 'python' }),
        jsx(SettingRow, { label: t('settings.daemon'), value: cfg.daemon_ssh ? t('settings.daemonRemote', cfg.daemon_ssh) : t('settings.daemonLocal'), key: 'daemon' }),
        jsx(SettingRow, { label: t('settings.envOverrides'), value: envEntries.length ? envEntries.map(([k, v]) => k + '=' + v).join(' · ') : t('settings.envNone'), mono: true, key: 'env' }),
        jsx(SettingRow, { label: t('settings.settingsFile'), value: data?.path, mono: true, key: 'path' }),
      ] }),
    ] }),
    jsxs('section', { className: 'space-y-3', children: [
      jsx('h2', { className: 'text-base font-semibold', children: t('settings.preferences') }),
      jsx(NumberField, { label: t('settings.brainSearchK'), value: value.brain_search_k, min: 1, max: 50,
        onChange: v => set({ brain_search_k: v }) }),
      jsxs('div', { className: 'flex flex-wrap items-center gap-2 text-xs', children: [
        jsx('span', { className: 'w-40 shrink-0 text-(--ui-text-tertiary)', children: t('settings.rememberTier') }),
        tiers.map(tier => action(brainTier(t, tier), () => set({ remember_tier: tier }),
          { key: tier, variant: value.remember_tier === tier ? 'secondary' : 'outline', 'aria-pressed': value.remember_tier === tier })),
      ] }),
      jsxs('div', { className: 'flex flex-wrap items-center gap-2 text-xs', children: [
        jsx('span', { className: 'w-40 shrink-0 text-(--ui-text-tertiary)', children: t('settings.memoryStore') }),
        stores.map(store => action(storeLabel[store] || store, () => set({ memory_store: store }),
          { key: store, variant: value.memory_store === store ? 'secondary' : 'outline', 'aria-pressed': value.memory_store === store })),
      ] }),
      jsx(NumberField, { label: t('settings.sessionLimit'), value: value.session_limit, min: 1, max: 100,
        onChange: v => set({ session_limit: v }) }),
      jsxs('div', { className: 'flex flex-wrap items-center gap-2 text-xs', children: [
        jsx('span', { className: 'w-40 shrink-0 text-(--ui-text-tertiary)', children: t('settings.autoRefresh') }),
        action(value.auto_refresh ? t('settings.on') : t('settings.off'), () => set({ auto_refresh: !value.auto_refresh }),
          { key: 'auto', variant: value.auto_refresh ? 'secondary' : 'outline', 'aria-pressed': Boolean(value.auto_refresh) }),
      ] }),
      jsxs('div', { className: 'flex flex-wrap items-center gap-2', children: [
        jsx(Button, {
          type: 'button', variant: 'secondary', disabled: !dirty || mutation.isPending,
          onClick: () => mutation.mutate(),
          children: mutation.isPending ? t('settings.saving') : t('settings.save'),
        }),
        dirty ? action(t('settings.reset'), () => setDraft(null), { key: 'reset' }) : null,
        mutation.isSuccess && !dirty
          ? jsx('span', { role: 'status', className: 'text-xs', children: t('settings.saved') })
          : null,
        mutation.isError
          ? jsx('span', { role: 'alert', className: 'text-xs', children: t('settings.saveError') })
          : null,
      ] }),
    ] }),
  ] });
}
function BrainTab({ useRead, post, invalidate, prefs = {} }) {
  const t = usePluginI18n(ID);
  const [sub, setSub] = useState('stats');
  const searchK = typeof prefs.brain_search_k === 'number' ? prefs.brain_search_k : 8;
  return jsxs('div', { className: 'space-y-4', children: [
    jsx('nav', { 'aria-label': t('brain.sections'), className: 'flex flex-wrap gap-2', children:
      ['stats', 'search', 'review', 'remember'].map(id =>
        action(t('brain.' + id), () => setSub(id), { key: id, variant: sub === id ? 'secondary' : 'outline', 'aria-pressed': sub === id })) }),
    sub === 'stats' ? jsx(BrainStatsView, { useRead, autoRefresh: prefs.auto_refresh !== false })
      : sub === 'search' ? jsx(BrainSearchView, { useRead, k: searchK })
      : sub === 'review' ? jsx(BrainReviewView, { useRead })
      : jsx(BrainRememberView, { post, invalidate, defaultTier: prefs.remember_tier }),
  ] });
}
function Page({ useRead, post, invalidate }) {
  const t = usePluginI18n(ID);
  // Locale is presentation only: never part of tab identity, route keys or query keys.
  const [tab, setTab] = useState('overview');
  const [memorySearch, setMemorySearch] = useState('');
  const [sessionsSearch, setSessionsSearch] = useState('');
  // null = "follow the saved preference"; the Memory tab's store filter only
  // stops following it once the user clicks one of the store buttons itself.
  const [store, setStore] = useState(null);
  // Search fields debounce into their query keys so one keystroke never
  // spawns a fetch (and an aborted cache entry) of its own.
  const memorySearchQ = useDebounced(memorySearch.trim(), 250);
  const sessionsSearchQ = useDebounced(sessionsSearch.trim(), 250);
  // Sidebar settings are cheap (one small JSON file) and always loaded: they
  // supply the defaults every other tab starts from.
  const settingsQ = useRead('/settings');
  const prefs = settingsQ.data?.settings || {};
  const activeStore = store ?? (prefs.memory_store || 'all');
  const sessionLimit = typeof prefs.session_limit === 'number' ? prefs.session_limit : SESSION_LIMIT;
  // The Brain tab exists only when the active profile's memory.provider is
  // duckbot-brain; while /profile is pending or failing it stays hidden.
  const profileQ = useRead('/profile');
  const isBrain = Boolean(profileQ.data?.is_brain);
  const tabs = ['overview', 'memory', 'sessions'].concat(isBrain ? ['brain'] : []).concat(['settings']);
  const active = tabs.includes(tab) ? tab : 'overview';
  // Lazy-load: each endpoint is fetched only while its tab is active.
  const overview = useRead('/overview', active === 'overview');
  const memory = useRead('/memory?store=' + encodeURIComponent(activeStore) + '&q=' + encodeURIComponent(memorySearchQ) + '&limit=' + MEMORY_LIMIT, active === 'memory');
  const sessions = useRead('/sessions?q=' + encodeURIComponent(sessionsSearchQ) + '&limit=' + sessionLimit, active === 'sessions');
  let body;
  if (active === 'brain') {
    body = jsx(BrainTab, { useRead, post, invalidate, prefs });
  } else if (active === 'settings') {
    if (settingsQ.isPending) body = jsx(Pending, {});
    else if (settingsQ.isError) body = jsx(Failure, { error: settingsQ.error, retry: settingsQ.refetch });
    else body = jsx(SettingsView, { data: settingsQ.data || {}, post, invalidate });
  } else {
    const query = active === 'overview' ? overview : active === 'memory' ? memory : sessions;
    if (query.isPending) body = jsx(Pending, {});
    else if (query.isError) body = jsx(Failure, { error: query.error, retry: query.refetch });
    else if (active === 'overview') body = jsx(Overview, { data: query.data || {} });
    else if (active === 'memory') body = jsx(MemoryTab, { data: query.data || {}, search: memorySearch, setSearch: setMemorySearch, store: activeStore, setStore });
    else body = jsx(SessionsTab, { data: query.data || {}, search: sessionsSearch, setSearch: setSessionsSearch });
  }
  return jsxs('main', { className: 'h-full overflow-auto p-5 space-y-5 text-sm text-(--ui-text-primary)', children: [
    jsx('h1', { className: 'text-xl font-semibold', children: t('title') }),
    jsx('p', { className: 'text-(--ui-text-secondary)', children: t('description') }),
    jsx('nav', { 'aria-label': t('sections'), className: 'flex flex-wrap gap-2', children:
      tabs.map(id => action(t('tabs.' + id), () => setTab(id), { key: id, variant: active === id ? 'secondary' : 'outline', 'aria-pressed': active === id })) }),
    body,
  ] });
}
export default {
  id: ID, name: 'Duck-Memory', defaultEnabled: false,
  register(ctx) {
    ctx.i18n.register(locales);
    let disposed = false;
    // A registration owns its cache, so hot reload cannot reuse a pending old request.
    const cache = [...root, ctx.source];
    const scopeNow = () => JSON.stringify([host.state.connectionId.get() || 'local', host.state.profile.get() || 'default']);
    function ScopedPage() {
      const connection = useValue(host.state.connectionId) || 'local';
      const profile = useValue(host.state.profile) || 'default';
      const scope = JSON.stringify([connection, profile]);
      const current = () => !disposed && scopeNow() === scope;
      function useRead(path, enabled = true) {
        return useQuery({
          queryKey: [...cache, connection, profile, path],
          enabled: enabled && current(), retry: false, gcTime: 0,
          // No previous/placeholder data: both scope and resource changes show loading.
          placeholderData: undefined,
          queryFn: async () => {
            if (!current()) throw new Error('Duck-Memory scope changed');
            // ctx.rest captures the route profile and connection before its first await.
            const result = await ctx.rest(path);
            if (!current()) throw new Error('Duck-Memory scope changed');
            return result;
          },
        });
      }
      // Writes are fenced to the same scope; after a remember every query of
      // this registration is invalidated so brain stats refresh.
      const post = async (path, body) => {
        if (!current()) throw new Error('Duck-Memory scope changed');
        return ctx.rest(path, { method: 'POST', body });
      };
      const invalidate = () => queryClient.invalidateQueries({ queryKey: cache });
      return jsx(Page, { useRead, post, invalidate }, scope);
    }
    ctx.onDispose(() => {
      disposed = true;
      void queryClient.cancelQueries({ queryKey: cache });
      queryClient.removeQueries({ queryKey: cache });
    });
    // Keep the route/render identity alive when static contribution labels change.
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => jsx(ScopedPage, {}) },
    ]);
    let removeLabels;
    const registerLabels = () => {
      removeLabels?.();
      const t = ctx.i18n.t;
      removeLabels = ctx.registerMany([
        { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: PATH, label: t('title'), codicon: 'database' } },
        { id: 'open', area: PALETTE_AREA, data: { id: 'memory-sidebar.open', label: t('open'),
          keywords: ['memory', 'sidebar', 'duck-memory', 'MEMORY.md', 'USER.md', 'sessions', 'persistent', 'brain', 'duckbot', 'rag'],
          run: () => host.navigate(PATH) } },
      ]);
    };
    registerLabels();
    ctx.i18n.onLocaleChange(registerLabels);
  },
};
