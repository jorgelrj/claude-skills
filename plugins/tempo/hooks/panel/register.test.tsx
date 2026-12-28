import type { EngineInterface, On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'
import type { MockClock } from 'claude-code/testing'

const PANE = {
  plugin: 'tempo',
  component: 'Pane',
  requestId: 'tempo',
  props: {
    title: 'TEMPO',
    isFocused: false,
    bodyColumns: 60,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 30 },
    view: {},
  },
} as const

const LIST = {
  now: '2026-12-17T10:00:00-03:00',
  host: 'mac',
  unreadable: [],
  tasks: [
    {
      tag: 'c00000000001', task: 'C-1', dir: '/app/.tempo/C-1', checkout: 'app', section: 'needs',
      reason: 'waiting on you: esc-1.md', issues: [], criteria: null, pr_live: {}, waiting_text: 'Which way?',
      state: { title: 'App part', stage: 'SPEC', status: 'WAITING-ON-JORGE', waiting: '.tempo/C-1/esc-1.md' },
    },
    {
      tag: 'r00000000001', task: 'T-2', dir: '/r/.tempo/T-2', checkout: 'r', section: 'running', reason: 'BUILD',
      issues: [], criteria: null, pr_live: {}, state: { title: 'Build me', stage: 'BUILD', status: 'RUNNING' },
    },
  ],
}
// A workspace parent in /ws whose child is C-1 in /app, beside the two projects of LIST: rows in /app, /ws and /r.
const parent = {
  tag: 'p00000000001', task: 'W-1', dir: '/ws/.tempo/W-1', checkout: 'ws', section: 'needs', reason: 'child app: waiting on you: esc-1.md',
  issues: [], criteria: null, pr_live: {}, state: { title: 'Two repos', stage: 'REPOS', status: 'RUNNING', children: { app: { folder: '/app/.tempo/C-1' } } },
}
const WS_LIST = { ...LIST, tasks: [parent, ...LIST.tasks] }
const PRS = { asked: 1, answered: 1, prs: [{ url: 'https://github.com/o/a/pull/7', repo: 'o/a', number: 7, task: 'T-2', tag: 'r00000000001', depth: 0, live: { state: 'OPEN', checks: { fail: 1 } }, trouble: ['CI red'], unverified: false }] }

// `tempo_dash.py campaigns --json`: none unless a test sets one (contract section 5 shape, trimmed).
const NO_CAMPAIGN = { version: 1, at: 1000, campaigns: [] }
let campaigns: unknown = NO_CAMPAIGN
const CAMPAIGN = {
  version: 1,
  at: 1000,
  campaigns: [{
    id: 'av-42', title: 'AV sprint 42', repo: '/app', state: 'RUNNING', reason: '', hold: null, summary: null,
    plan_md: '/app/.tempo/campaigns/av-42/plan.md',
    counts: { total: 3, done: 1, running: 1, waiting: 1, needs_you: 1, pending: 0, ready: 0, failed: 0, blocked_by: 0, skipped: 0 },
    progress: 0.33, weight: { used: 2, max: 6 }, usd: null, eta: null, eta_hours: null, critical_path: [],
    waves: [
      [{ id: 'AV-1', key: 'AV-1', status: 'DONE', wave: 0, weight: 2, waits_on: [], prs: [{ url: 'https://github.com/o/app/pull/12', state: 'OPEN', ci: 'green' }] }],
      [{ id: 'AV-2', key: 'AV-2', status: 'WAITING', wave: 1, weight: 2, waits_on: [{ id: 'AV-1', kind: 'after-pr', met: true, why: '' }], prs: [] },
       { id: 'AV-3', key: 'AV-3', status: 'RUNNING', wave: 1, weight: 2, waits_on: [], prs: [] }],
    ],
    needs_you: [{ node: 'AV-2', key: 'AV-2', kind: 'question', text: 'AV-2 waits at GATE-SPEC', question: '/app/.tempo/AV-2/esc-1.md', pr: null,
                  actions: [{ label: 'Answer', fill: '/tempo:campaign answer av-42 AV-2 ' }] }],
  }],
}

const RUN = { command: 'tempo:panel', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 160 } } as const

// `dash` gives dash.json, naming the panel's own script as `script`; `fails` makes `list` end with that stderr.
type Extra = { dash?: (script: string) => object; fails?: () => string; fetched?: string[] }
// The version of the panel's own plugin.json.
const VERSION = '9.9.9'

// Stands for the engine: the scripts are there, no dashboard runs, and tempo_dash.py answers from canned JSON.
function engine(on: On, runs: string[][], status: (string | undefined)[], scripts = true, list: () => unknown = () => LIST, sent: string[] = [], env: Record<string, string> = {}, extra: Extra = {}): MockClock {
  let script = ''
  const clock = mock.clock(on, { now: 1_000_000 })
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('tool.register', (_, e) => ({ value: { tool: `mcp__tempo__${e.name}` } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('ui.status', (_, e) => {
    status.push(e.text)
    return { value: undefined }
  })
  on('ui.notify', (_, e) => {
    sent.push(e.text)
    return { value: { isSent: true, channel: 'terminal_bell' } }
  })
  let root = '/'
  on('session.start', (_, e) => {
    root = e.cwd
    return { cwd: e.cwd }
  })
  on('session.root', () => ({ value: root }))
  on('env.get', (_, e) => ({ value: env[e.name] }))
  on('process.hookEnv', () => ({ value: { CLAUDE_PID: '1' } }))
  on('fs.stat', (_, e) => {
    if (String(e.path).endsWith('tempo_dash.py')) script = String(e.path)
    return scripts || !String(e.path).endsWith('tempo_dash.py')
      ? { value: { kind: 'file', size: 1, mtimeMs: 0, isLink: false } }
      : { deny: 'ENOENT' }
  })
  on('fs.read', (_, e) => {
    if (String(e.path).endsWith('/.claude-plugin/plugin.json')) return { value: JSON.stringify({ name: 'tempo', version: VERSION }) }
    return extra.dash && String(e.path).endsWith('/dash.json') ? { value: JSON.stringify(extra.dash(script)) } : { deny: 'ENOENT' }
  })
  on('http.fetch', (_, e) => {
    extra.fetched?.push(String(e.url))
    return { value: { ok: true, status: 200, headers: {}, text: JSON.stringify(e.url.endsWith('/api/tasks') ? list() : NO_CAMPAIGN) } }
  })
  campaigns = NO_CAMPAIGN
  on('process.run', (_, e) => {
    runs.push([...e.argv].slice(2))
    const stderr = e.argv.includes('list') ? extra.fails?.() : undefined
    if (stderr) return { value: { exitCode: 5, stdout: '', stderr, isStdoutTruncated: false, isStderrTruncated: false } }
    const out = e.argv.includes('prs') ? PRS : e.argv.includes('campaigns') ? campaigns : list()
    return { value: { exitCode: 0, stdout: JSON.stringify(out), stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  return clock
}

test('a session no person sits at gets nothing', async ($, on) => {
  const runs: string[][] = []
  const status: (string | undefined)[] = []
  engine(on, runs, status)
  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  expect(runs).toEqual([])
  expect(status).toEqual([])
})

test('where the panel is off, /tempo:panel runs its markdown command instead of opening a pane', async ($, on) => {
  const runs: string[][] = []
  const status: (string | undefined)[] = []
  engine(on, runs, status)
  on('command.run', () => ({ text: 'commands/panel.md ran' }))
  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  const got = await $.command.run(RUN)
  expect(got.text).toBe('commands/panel.md ran') // the panel's own answer would be 'TEMPO panel opened.'
  expect(runs).toEqual([])
})

test('/tempo:panel takes <project>/<id> and says when an id names no task', async ($, on) => {
  const clock = engine(on, [], [])
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.settle()
  expect((await $.command.run({ ...RUN, args: 'app/C-1' })).text).toBe('TEMPO panel opened.')
  expect((await $.command.run({ ...RUN, args: 'nope/C-1' })).text).toBe('TEMPO panel opened. No listed TEMPO task nope/C-1; showing the list.')
})

test('a fleet worker (interactive, TEMPO_FLEET set) gets nothing', async ($, on) => {
  const runs: string[][] = []
  const status: (string | undefined)[] = []
  const clock = engine(on, runs, status, true, () => LIST, [], { TEMPO_FLEET: 'K-1' })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.settle()
  expect(runs).toEqual([])
  expect(status).toEqual([])
})

test('missing tempo scripts: quiet, and the pane says why', async ($, on) => {
  const runs: string[][] = []
  const status: (string | undefined)[] = []
  engine(on, runs, status, false)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(runs).toEqual([])
  expect(status).toEqual([])
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /not found/ }))?.text).toContain('tempo scripts were not found')
  await ui.unmount()
})

test('the pane lists tasks by section, opens one, and Resume only fills the prompt', async ($, on) => {
  const runs: string[][] = []
  const status: (string | undefined)[] = []
  const filled: string[] = []
  const clock = engine(on, runs, status)
  on('prompt.fill', (_, e) => {
    filled.push(e.text)
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await $.command.run({ ...RUN, args: '--all' }) // every project, so the rows of /r are listed too
  await clock.settle()
  expect(runs[0]).toEqual(['list', '--json', '--lite'])
  expect(status.filter(Boolean).pop()).toBe('1 needs you (app/C-1) · 1 running')

  for (const surface of ['terminal', 'desktop'] as const) {
    filled.length = 0
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /NEEDS YOU/ }))?.text).toBe('NEEDS YOU · 1')
    expect((await ui.find({ type: 'Text', text: /^RUNNING/ }))?.text).toBe('RUNNING · 1')
    expect((await ui.find({ key: 'tc00000000001' }))?.text).toMatch(/^■ app\/C-1 App part\s+waits on you/)
    expect((await ui.find({ key: 'tab-tasks' }))?.text).toBe('Tasks 2 · 1 !')
    await ui.press({ key: 'tc00000000001' })
    expect(await ui.find({ type: 'Text', text: /Which way/ })).toBeDefined()
    await ui.press({ key: 'resume' })
    expect(filled).toEqual(['/tempo:resume C-1 '])
    await ui.press({ key: 'back' })
    await ui.press({ key: 'tab-prs' })
    await clock.settle()
    expect(runs.some(r => r[0] === 'prs')).toBe(true)
    expect(await ui.find({ type: 'Button', text: /#7 T-2\s+CI red/ })).toBeDefined()
    expect(runs.every(r => ['list', 'prs', 'campaigns'].includes(r[0] ?? ''))).toBe(true) // reads only
    expect(await ui.find({ key: 'tab-campaign' })).toBeUndefined() // no campaign, no tab
    await ui.press({ key: 'tab-tasks' })
    await ui.unmount()
  }
})

test("another repo's task fills nothing: the pane says where to run it and copies that folder", async ($, on) => {
  const filled: string[] = []
  const copied: string[] = []
  const clock = engine(on, [], [])
  on('prompt.fill', (_, e) => {
    filled.push(e.text)
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  on('ui.copy', (_, e) => {
    copied.push(e.text)
    return { value: { isCopied: true } }
  })
  await $.session.start({ cwd: '/r', surface: 'terminal', isInteractive: true })
  await $.command.run({ ...RUN, args: '--all' }) // /app's task is another project's: list every project
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ key: 'resume:c00000000001' })).toBeUndefined()
  await ui.press({ key: 'where:c00000000001' })
  expect(copied).toEqual(['/app'])
  await ui.press({ key: 'tc00000000001' })
  expect(await ui.find({ key: 'resume' })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /open a session in/ }))?.text).toContain('open a session in /app and run /tempo:resume C-1')
  await ui.press({ key: 'copy-repo' })
  expect(copied).toEqual(['/app', '/app'])
  expect(filled).toEqual([])
  await ui.unmount()
})

test('a task opened from the PRs list stops the GitHub refresh', async ($, on) => {
  const runs: string[][] = []
  let body: unknown = LIST
  const clock = engine(on, runs, [], true, () => body)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run(RUN)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'tab-prs' })
  await clock.settle()
  await ui.press({ key: 'pr-https://github.com/o/a/pull/7' })
  expect(await ui.find({ type: 'Button', text: /Back/ })).toBeDefined()
  const asked = runs.filter(r => r[0] === 'prs').length
  for (let n = 0; n < 15; n++) {
    body = { ...LIST, at: n } // a new list each tick redraws the detail view
    await clock.advance(20_000)
  }
  expect(runs.filter(r => r[0] === 'prs').length).toBe(asked)
  await ui.unmount()
})

test('the read-only tool answers from the same read', async ($, on) => {
  const runs: string[][] = []
  const clock = engine(on, runs, [])
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await clock.settle()
  const all = await $.tool.call({ tool: 'mcp__tempo__tasks' })
  expect(String(all.result)).toContain('NEEDS YOU\n- app/C-1 SPEC/WAITING-ON-JORGE')
  const one = await $.tool.call({ tool: 'mcp__tempo__tasks', task: 'C-1' })
  expect(String(one.result)).toContain('Resume with /tempo:resume C-1')
  const away = await $.tool.call({ tool: 'mcp__tempo__tasks', task: 'r/T-2' })
  expect(String(away.result)).toContain('To resume it, open a session in /r and run /tempo:resume T-2')
})

test('notifies a change seen while watching, never a task seen for the first time', async ($, on) => {
  const sent: string[] = []
  let body: unknown = LIST
  const clock = engine(on, [], [], true, () => body, sent)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.settle()
  expect(sent).toEqual([]) // the first read is a baseline
  const done = { ...LIST.tasks[1]!, section: 'done', reason: 'done', state: { ...LIST.tasks[1]!.state, stage: 'DONE', status: 'DONE' } }
  const fresh = { ...LIST.tasks[1]!, tag: 'n00000000001', task: 'T-9' }
  body = { ...LIST, tasks: [LIST.tasks[0]!, done, fresh] }
  await clock.advance(20_000)
  expect(sent).toEqual(['r/T-2 done: done'])
})

test("a task is here only when its .tempo/ is in the session's own folder, git's top folder aside", async ($, on) => {
  let body: unknown = { ...LIST, tasks: [{ ...LIST.tasks[0]!, dir: '/app/sub/.tempo/C-1', checkout: 'sub' }] }
  const clock = engine(on, [], [], true, () => body)
  on('vcs.detect', () => ({ vcs: 'git', root: '/app', mainRoot: '/app', revision: null, branch: 'main', defaultBranch: 'main', remote: null }))
  // the session sits in the very folder the pane tells you to open
  await $.session.start({ cwd: '/app/sub', surface: 'terminal', isInteractive: true })
  await $.command.run(RUN)
  await clock.settle()
  const one = await $.tool.call({ tool: 'mcp__tempo__tasks', task: 'C-1' })
  expect(String(one.result)).toContain('Resume with /tempo:resume C-1')
  // a task of git's top folder is not here: resume would read /app/sub/.tempo/C-1
  body = LIST
  await clock.advance(20_000)
  const top = await $.tool.call({ tool: 'mcp__tempo__tasks', task: 'C-1' })
  expect(String(top.result)).toContain('To resume it, open a session in /app and run /tempo:resume C-1')
})

test("a workspace child is resumed through its parent from the workspace root's session", async ($, on) => {
  const filled: string[] = []
  const parent = {
    tag: 'p00000000001', task: 'W-1', dir: '/ws/.tempo/W-1', checkout: 'ws', section: 'needs', reason: 'child app: waiting on you: esc-1.md',
    issues: [], criteria: null, pr_live: {}, state: { title: 'Two repos', stage: 'REPOS', status: 'RUNNING', children: { app: { folder: '/app/.tempo/C-1' } } },
  }
  const clock = engine(on, [], [], true, () => ({ ...LIST, tasks: [parent, ...LIST.tasks] }))
  on('prompt.fill', (_, e) => {
    filled.push(e.text)
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  await $.session.start({ cwd: '/ws', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: 'app/C-1' })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'resume' })
  expect(filled).toEqual(['/tempo:resume W-1 '])
  await ui.unmount()
})

test("a finished workspace child's Follow-up stays on the child, in its own folder; only Resume goes to the parent", async ($, on) => {
  const filled: string[] = []
  const parent = {
    tag: 'p00000000001', task: 'W-1', dir: '/ws/.tempo/W-1', checkout: 'ws', section: 'needs', reason: 'child app: done, with PR #7: CI red',
    issues: [], criteria: null, pr_live: {}, state: { title: 'Two repos', stage: 'REPOS', status: 'RUNNING', children: { app: { folder: '/app/.tempo/C-1' } } },
  }
  const url = 'https://github.com/o/app/pull/7'
  const child = {
    ...LIST.tasks[0]!, section: 'needs', reason: 'done, with PR #7: CI red', waiting_text: null,
    pr_live: { [url]: { state: 'OPEN', checks: { fail: 1 }, unverified: false } },
    state: { title: 'App part', stage: 'DONE', status: 'DONE', prs: [{ url }] },
  }
  const clock = engine(on, [], [], true, () => ({ ...LIST, tasks: [parent, child] }))
  on('prompt.fill', (_, e) => {
    filled.push(e.text)
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: 'app/C-1' })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'follow' })
  expect(filled).toEqual(['/tempo:resume C-1 fix PR #7: CI red. '])
  expect(await ui.find({ key: 'resume' })).toBeUndefined() // its parent runs it, from /ws
  expect((await ui.find({ type: 'Text', text: /open a session in \/ws/ }))?.text).toContain('open a session in /ws and run /tempo:resume W-1')
  await ui.unmount()
})

test('the Campaign tab: a bar, NEEDS YOU with its action filling the prompt, waves as columns, a note per new need', async ($, on) => {
  const filled: string[] = []
  const sent: string[] = []
  const runs: string[][] = []
  const clock = engine(on, runs, [], true, () => LIST, sent)
  campaigns = CAMPAIGN
  on('prompt.fill', (_, e) => {
    filled.push(e.text)
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await $.command.run(RUN)
  await clock.settle()
  expect(runs).toContainEqual(['campaigns', '--json'])
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ key: 'tab-campaign' }))?.text).toBe('Campaign 1/3 · 1 !')
  await ui.press({ key: 'tab-campaign' })
  expect((await ui.find({ type: 'Text', text: /^\[#/ }))?.text).toBe('[###-------] 1/3  ETA -  w2/6')
  expect(await ui.find({ type: 'Text', text: /AV-2 waits at GATE-SPEC/ })).toBeDefined()
  expect((await ui.find({ type: 'Text', text: /AV-1 #12/ }))?.text).toBe('✔ done AV-1 #12 green')
  expect((await ui.find({ type: 'Text', text: /waiting AV-2/ }))?.text).toBe('■ waiting AV-2')
  expect((await ui.find({ type: 'Text', text: /^wave 1/ }))?.text).toBe('wave 1')
  await ui.press({ key: 'act:av-42:0:0' })
  expect(filled).toEqual(['/tempo:campaign answer av-42 AV-2 '])
  expect(sent).toEqual([]) // the first read is a baseline

  // a new need gives one note; the same need on the next read gives none
  const next = structuredClone(CAMPAIGN)
  next.campaigns[0]!.needs_you.push({ node: 'AV-3', key: 'AV-3', kind: 'stalled', text: 'AV-3 stalled', question: '', pr: null,
    actions: [{ label: 'Resume', fill: '/tempo:campaign resume av-42 AV-3 ' }] })
  campaigns = next
  await clock.advance(20_000)
  await clock.advance(20_000)
  expect(sent).toEqual(['campaign av-42: AV-3 stalled'])

  // no campaign left: the tab goes and the view falls back to the tasks
  campaigns = NO_CAMPAIGN
  await clock.advance(20_000)
  expect(await ui.find({ key: 'tab-campaign' })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /NEEDS YOU/ }))?.text).toBe('NEEDS YOU · 1')
  await ui.unmount()
})

test('the Campaign tab: a usage limit shows its window, percentage and reset, with one note in and one out', async ($, on) => {
  const sent: string[] = []
  const clock = engine(on, [], [], true, () => LIST, sent)
  campaigns = CAMPAIGN
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await $.command.run(RUN)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'tab-campaign' })

  const limited = structuredClone(CAMPAIGN) as typeof CAMPAIGN & { campaigns: Record<string, unknown>[] }
  Object.assign(limited.campaigns[0]!, {
    state: 'LIMIT', reason: 'usage five_hour 96% (max 95); resumes at 15:00',
    limit: { window: 'five_hour', used_pct: 96, resets_at: 1_000_000, reason: 'usage five_hour 96% (max 95); resumes at 15:00', source: 'usage', since: 900 },
    usage: { state: 'fresh', age_s: 60, five_hour: { used_pct: 96, resets_at: 1_000_000, age_s: 60, source: 'statusline' }, seven_day: null },
  })
  campaigns = limited
  await clock.advance(20_000)
  await clock.advance(20_000)
  expect(sent).toEqual(['campaign av-42 waits out a usage limit: usage five_hour 96% (max 95); resumes at 15:00; it resumes by itself'])
  expect((await ui.find({ type: 'Text', text: /^limit: / }))?.text).toBe('limit: usage five_hour 96% (max 95); resumes at 15:00')
  expect((await ui.find({ type: 'Text', text: /^5h window 96%/ }))?.text).toMatch(/^5h window 96% · resets .+ \(in .+\) · resumes by itself$/)
  expect((await ui.find({ type: 'Text', text: /^usage 5h 96%/ }))?.text).toMatch(/^usage 5h 96% @.+ · read 1 min ago$/)
  // no Resume for a usage limit: it lifts by itself
  expect(await ui.find({ type: 'Text', text: /NEEDS YOU · 2/ })).toBeUndefined()

  const back = structuredClone(CAMPAIGN) as typeof CAMPAIGN & { campaigns: Record<string, unknown>[] }
  Object.assign(back.campaigns[0]!, { reason: 'resumed: the five_hour window reset' })
  campaigns = back
  await clock.advance(20_000)
  await clock.advance(20_000)
  expect(sent.slice(1)).toEqual(['campaign av-42 running again: resumed: the five_hour window reset'])
  expect(await ui.find({ type: 'Text', text: /^5h window/ })).toBeUndefined()
  await ui.unmount()
})

test("another repo's campaign fills nothing: the tab says where to run each action and copies that folder", async ($, on) => {
  const filled: string[] = []
  const copied: string[] = []
  const clock = engine(on, [], [])
  campaigns = CAMPAIGN
  on('prompt.fill', (_, e) => {
    filled.push(e.text)
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  on('ui.copy', (_, e) => {
    copied.push(e.text)
    return { value: { isCopied: true } }
  })
  await $.session.start({ cwd: '/r', surface: 'terminal', isInteractive: true })
  await $.command.run(RUN)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'tab-campaign' })
  expect(await ui.find({ key: 'act:av-42:0:0' })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /open a session in/ }))?.text).toContain('open a session in /app and run /tempo:campaign answer av-42 AV-2')
  await ui.press({ key: 'camp-where:av-42' })
  expect(copied).toEqual(['/app'])
  expect(filled).toEqual([])
  await ui.unmount()
})

test("the pane lists only this project's tasks by default", async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: '' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ key: 'tc00000000001' })).toBeDefined()
  expect(await ui.find({ key: 'tr00000000001' })).toBeUndefined() // /r is another project
  expect(await ui.find({ key: 'tp00000000001' })).toBeUndefined() // so is the /ws parent, but its child is listed
  expect((await ui.find({ key: 'tab-tasks' }))?.text).toBe('Tasks 1 · 1 !')
  await ui.unmount()
})

test("a workspace's children in other repos are in its project", async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/ws', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: '' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ key: 'tp00000000001' })).toBeDefined()
  expect(await ui.find({ key: 'tc00000000001' })).toBeDefined() // /app is its child's repo
  expect(await ui.find({ key: 'tr00000000001' })).toBeUndefined()
  expect((await ui.find({ key: 'tab-tasks' }))?.text).toBe('Tasks 2 · 1 !')
  expect((await ui.find({ type: 'Text', text: /other projects/ }))?.text).toBe('+1 in other projects')
  await ui.unmount()
})

test('the scope key switches between this project and all projects', async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: '' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ key: 'scope' }))?.text).toBe('All projects')
  await ui.press({ key: 'scope' })
  expect(await ui.find({ key: 'tr00000000001' })).toBeDefined()
  expect((await ui.find({ key: 'scope' }))?.text).toBe('This project')
  expect((await ui.find({ key: 'tab-tasks' }))?.text).toBe('Tasks 3 · 1 !')
  await ui.press({ key: 'scope' })
  expect(await ui.find({ key: 'tr00000000001' })).toBeUndefined()
  expect((await ui.find({ key: 'scope' }))?.text).toBe('All projects')
  await ui.unmount()
})

test('the panel command takes --all and keeps it', async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await $.command.run(RUN)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ key: 'tr00000000001' })).toBeUndefined()
  expect((await $.command.run({ ...RUN, args: '--all' })).text).toBe('TEMPO panel opened.')
  expect(await ui.find({ key: 'tr00000000001' })).toBeDefined()
  expect((await $.command.run(RUN)).text).toBe('TEMPO panel opened.') // a plain command never resets it
  expect(await ui.find({ key: 'tr00000000001' })).toBeDefined()
  // --all with an id does both: all projects, and that task opened
  await $.command.run(RUN)
  const got = await $.command.run({ ...RUN, args: '--all C-1' })
  expect(got.text).toBe('TEMPO panel opened.')
  expect(await ui.find({ type: 'Text', text: /Which way/ })).toBeDefined()
  await ui.unmount()
})

test('the pane says how many tasks other projects hide', async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: '' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /other projects/ }))?.text).toBe('+2 in other projects') // W-1 needs you only through C-1, which is listed
  await ui.press({ key: 'scope' })
  expect(await ui.find({ type: 'Text', text: /other projects/ })).toBeUndefined()
  await ui.press({ key: 'scope' })
  await ui.press({ key: 'tab-prs' })
  expect(await ui.find({ type: 'Text', text: /other projects/ })).toBeUndefined() // the Tasks view only
  await ui.unmount()
})

test('an unknown session folder lists every project', async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: '' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  for (const key of ['tc00000000001', 'tr00000000001', 'tp00000000001']) expect(await ui.find({ key })).toBeDefined()
  expect(await ui.find({ key: 'scope' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /other projects/ })).toBeUndefined()
  expect((await ui.find({ key: 'tab-tasks' }))?.text).toBe('Tasks 3 · 1 !')
  await ui.unmount()
})

test('a task named by id opens even when its project is hidden', async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: 'r/T-2' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ key: 'back' })).toBeDefined() // the detail of r/T-2
  expect(await ui.find({ key: 'copy' })).toBeDefined()
  await ui.press({ key: 'back' })
  expect(await ui.find({ key: 'tr00000000001' })).toBeUndefined() // back to the filtered list
  expect(await ui.find({ key: 'tc00000000001' })).toBeDefined()
  await ui.unmount()
})

test('an empty project says so and counts the rest', async ($, on) => {
  const clock = engine(on, [], [], true, () => WS_LIST)
  await $.session.start({ cwd: '/empty', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: '' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /No TEMPO task/ }))?.text).toBe('No TEMPO task in this project in the last 24 hours.')
  expect((await ui.find({ type: 'Text', text: /other projects/ }))?.text).toBe('+2 in other projects, 1 needs you')
  expect((await ui.find({ key: 'scope' }))?.text).toBe('All projects')
  await ui.press({ key: 'scope' })
  expect(await ui.find({ type: 'Text', text: /No TEMPO task/ })).toBeUndefined()
  await ui.unmount()
})

test('a list with no task at all keeps the all-projects empty text and no hidden line', async ($, on) => {
  const clock = engine(on, [], [], true, () => ({ ...LIST, tasks: [] }))
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await clock.settle()
  await $.command.run({ ...RUN, args: '' })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /No TEMPO task/ }))?.text).toBe('No TEMPO task running or changed in the last 24 hours.')
  expect(await ui.find({ type: 'Text', text: /other projects/ })).toBeUndefined()
  await ui.unmount()
})

test('no note for a stop of a task whose owners hold this session', async ($, on) => {
  const sent: string[] = []
  const running = { ...LIST.tasks[1]!, owners: [7, 1] }
  const other = { ...LIST.tasks[1]!, tag: 'm00000000001', task: 'T-3', dir: '/r/.tempo/T-3', owners: [7] }
  const waits = (t: typeof running) => ({ ...t, section: 'needs', reason: 'waiting on you: esc-2.md', state: { ...t.state, status: 'WAITING-ON-JORGE' } })
  let body: unknown = { ...LIST, tasks: [running, other] }
  const clock = engine(on, [], [], true, () => body, sent)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.settle()
  body = { ...LIST, tasks: [waits(running), waits(other)] }
  await clock.advance(20_000)
  expect(sent).toEqual(['r/T-3 waits on you: waiting on you: esc-2.md'])
})

test("a list that fails shows the script's last error line", async ($, on) => {
  const fails = () => 'Traceback (most recent call last):\n  File "x"\nNOT IMPORTED: /r: run tempo_state.py db import-files\n'
  const clock = engine(on, [], [], true, () => LIST, [], {}, { fails })
  await $.session.start({ cwd: '/app', surface: 'terminal', isInteractive: true })
  await $.command.run(RUN)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /Read failed/ }))?.text).toBe('Read failed: NOT IMPORTED: /r: run tempo_state.py db import-files')
  await ui.unmount()
})

test("the dashboard's port is used when its script and version are this panel's own", async ($, on) => {
  const runs: string[][] = []
  const fetched: string[] = []
  const clock = engine(on, runs, [], true, () => LIST, [], {}, { dash: script => ({ port: 4399, script, version: VERSION }), fetched })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.settle()
  expect(fetched).toEqual(['http://127.0.0.1:4399/api/tasks', 'http://127.0.0.1:4399/api/campaigns'])
  expect(runs).toEqual([])
})

for (const [name, record] of [
  ['another script', () => ({ port: 4399, script: '/other/tempo/skills/orchestrator/scripts/tempo_dash.py', version: VERSION })],
  ['no script, as an older server wrote it', () => ({ port: 4399 })],
  ['another version', (script: string) => ({ port: 4399, script, version: '9.9.8' })],
  ['no version', (script: string) => ({ port: 4399, script })],
] as const) {
  test(`the port of a server of ${name} is not used`, async ($, on) => {
    const runs: string[][] = []
    const fetched: string[] = []
    const clock = engine(on, runs, [], true, () => LIST, [], {}, { dash: record, fetched })
    await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
    await clock.settle()
    expect(fetched).toEqual([])
    expect(runs[0]).toEqual(['list', '--json', '--lite'])
  })
}

test('each answer of the main conversation ends with what waits, and nothing when nothing does', async ($, on) => {
  const wait = { where: 'campaign c-1/A', what: 'question at SPEC', since: 1000, answer: '/tempo:campaign answer c-1 A <answer>' }
  let items: unknown[] = [wait, wait]
  let fails = ''
  const clock = engine(on, [], [], true, () => ({ ...LIST, waiting: { items, unreadable: [] } }), [], {}, { fails: () => fails })
  on('turn.complete', (_, e) => ({ text: e.answer }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.settle()
  const turn = { answer: 'Hello.', durationMs: 1, isAborted: false, turnId: 't', reason: 'answer' } as const
  const line = 'waits on you: campaign c-1/A (0m): question at SPEC · /tempo:campaign answer c-1 A <answer> · +1 more: /tempo:waiting'
  for (let i = 0; i < 3; i += 1) expect((await $.turn.complete(turn)).text).toBe(line) // still there some messages later
  expect((await $.turn.complete({ ...turn, agentId: 'a1' })).text).toBe('Hello.')
  items = []
  expect((await $.turn.complete(turn)).text).toBe('Hello.')
  fails = 'REFUSED: the store is damaged'
  expect((await $.turn.complete(turn)).text).toBe('what waits on you could not be read: REFUSED: the store is damaged')
  expect((await $.turn.complete(turn)).text).toBe('Hello.') // said once
})
