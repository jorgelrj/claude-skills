import type { On } from 'claude-code'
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
const PRS = { asked: 1, answered: 1, prs: [{ url: 'https://github.com/o/a/pull/7', repo: 'o/a', number: 7, task: 'T-2', tag: 'r00000000001', depth: 0, live: { state: 'OPEN', checks: { fail: 1 } }, trouble: ['CI red'], unverified: false }] }

const RUN = { command: 'tempo:panel', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 160 } } as const

// Stands for the engine: the scripts are there, no dashboard runs, and tempo_dash.py answers from canned JSON.
function engine(on: On, runs: string[][], status: (string | undefined)[], scripts = true, list: () => unknown = () => LIST, sent: string[] = [], env: Record<string, string> = {}): MockClock {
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
  on('fs.stat', (_, e) => (scripts || !String(e.path).endsWith('tempo_dash.py')
    ? { value: { kind: 'file', size: 1, mtimeMs: 0, isLink: false } }
    : { deny: 'ENOENT' }))
  on('fs.read', () => ({ deny: 'ENOENT' }))
  on('process.run', (_, e) => {
    runs.push([...e.argv].slice(2))
    const out = e.argv.includes('prs') ? PRS : list()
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
  await $.command.run(RUN)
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
    expect(runs.every(r => r[0] === 'list' || r[0] === 'prs')).toBe(true) // reads only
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
  await $.command.run(RUN)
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
