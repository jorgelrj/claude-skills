import { expect, test } from 'claude-code/testing'

import {
  childrenOf,
  describe,
  factOf,
  followUpFill,
  look,
  noteOf,
  prFact,
  since,
  whatTone,
  notes,
  driver,
  isHere,
  repoOf,
  resumeFill,
  runIn,
  seenOf,
  findTasks,
  label,
  statusText,
  toPrs,
  toTasks,
  topLevel,
} from './logic'

const URL7 = 'https://github.com/o/app/pull/7'

// Rows as `tempo_dash.py list --json --lite` prints them (tests/test_panel.py checks the script still prints these keys).
function body() {
  return {
    now: '2026-12-17T10:00:00-03:00',
    host: 'mac',
    unreadable: [],
    tasks: [
      {
        tag: 'p00000000001', task: 'W-1', dir: '/ws/.tempo/W-1', checkout: 'ws', section: 'needs',
        reason: 'child app: waiting on you: esc-1.md', issues: [], criteria: null, pr_live: {}, waiting_text: null,
        state: { title: 'Two repos', stage: 'REPOS', status: 'RUNNING', flow: 'WORKSPACE', children: { app: { folder: '/app/.tempo/C-1/' } } },
      },
      {
        tag: 'c00000000001', task: 'C-1', dir: '/app/.tempo/C-1', checkout: 'app', section: 'needs',
        reason: 'waiting on you: esc-1.md', issues: [], criteria: null, pr_live: {}, waiting_text: 'Which way?\n(a) or (b)',
        state: { title: 'App part', stage: 'SPEC', status: 'WAITING-ON-JORGE', waiting: '.tempo/C-1/esc-1.md', flow: 'FEATURE' },
      },
      {
        tag: 'r00000000001', task: 'T-2', dir: '/r/.tempo/T-2', checkout: 'r', section: 'running', reason: 'BUILD',
        issues: [], criteria: null, pr_live: {}, state: { title: 'Build me', stage: 'BUILD', status: 'RUNNING', autopilot: true },
      },
      {
        tag: 'd00000000001', task: 'T-3', dir: '/r/.tempo/T-3', checkout: 'r', section: 'needs',
        reason: 'done, with PR #7: CI red', issues: [{ text: 'PR #7: CI red', needs: true }],
        criteria: { met: 2, total: 3, unmet: ['AC-2 FAIL'], file: 'qa-r1.md', round: 1 },
        pr_live: { [URL7]: { state: 'OPEN', checks: { fail: 1 }, unverified: false } },
        state: { title: 'Shipped', stage: 'DONE', status: 'DONE', prs: [{ url: URL7 }, { url: 'https://github.com/o/app/pull/6', state: 'MERGED' }] },
      },
      { tag: '', task: 'broken' },
    ],
  }
}

test('rows keep the script verdicts and nest children', () => {
  const tasks = toTasks(body())
  expect(tasks.map(t => t.task)).toEqual(['W-1', 'C-1', 'T-2', 'T-3'])
  expect(topLevel(tasks, 'needs').map(t => t.task)).toEqual(['W-1', 'T-3'])
  expect(childrenOf(tasks, 'p00000000001').map(t => t.task)).toEqual(['C-1'])
  const done = tasks[3]
  expect(done?.criteria).toBe('2/3')
  expect(done?.prs).toEqual([{ url: URL7, number: '7', trouble: ['CI red'], liveState: 'OPEN', unverified: false }])
  expect(toTasks(null)).toEqual([])
  expect(toTasks({ tasks: 'no' })).toEqual([])
})

test('a task is named by its project, since a T-NNN id is numbered per repo', () => {
  expect(label({ task: 'T-007', checkout: 'tempo' })).toBe('tempo/T-007')
  expect(label({ task: 'T-007', checkout: '' })).toBe('T-007')
})

test('the status line counts what needs you and what runs', () => {
  const tasks = toTasks(body())
  expect(statusText(tasks)).toBe('2 needs you · 1 running')
  expect(statusText(tasks.filter(t => t.task === 'T-2' || t.task === 'T-3'))).toBe('1 needs you (r/T-3) · 1 running')
  expect(statusText([])).toBeUndefined()
})

test('notifications: never on the first read or for a new task; no waiting note for the owning session', () => {
  const tasks = toTasks(body())
  expect(notes(null, tasks, new Set())).toEqual([])
  const before = seenOf(tasks)
  const running = { status: 'RUNNING', section: 'running' as const, reason: 'BUILD' }
  before['c00000000001'] = { status: 'RUNNING', section: 'running', reason: 'SPEC' }
  before['d00000000001'] = running
  delete before['r00000000001']
  const got = notes(before, tasks, new Set())
  expect(got.map(n => n.text)).toEqual(['app/C-1 waits on you: waiting on you: esc-1.md', 'r/T-3 done: done, with PR #7: CI red'])
  expect(notes(before, tasks, new Set(['/app/.tempo/C-1'])).map(n => n.key)).toEqual(['d00000000001'])
  expect(notes(seenOf(tasks), tasks, new Set())).toEqual([])
})

test('notifications: one child stop gives one note, and none in the session that runs its workspace parent', () => {
  const tasks = toTasks(body())
  const before = seenOf(tasks)
  before['p00000000001'] = { status: 'RUNNING', section: 'running', reason: 'REPOS' }
  before['c00000000001'] = { status: 'RUNNING', section: 'running', reason: 'SPEC' }
  expect(notes(before, tasks, new Set()).map(n => n.text)).toEqual(['app/C-1 waits on you: waiting on you: esc-1.md'])
  expect(notes(before, tasks, new Set(['/ws/.tempo/W-1']))).toEqual([])
  expect(notes(before, tasks, new Set(['/app/.tempo/C-1']))).toEqual([])
  // A child seen for the first time gives no note of its own, so the parent speaks for it, except to its own session.
  delete before['c00000000001']
  expect(notes(before, tasks, new Set()).map(n => n.text)).toEqual(['ws/W-1 needs you: child app: waiting on you: esc-1.md'])
  expect(notes(before, tasks, new Set(['/ws/.tempo/W-1']))).toEqual([])
})

test('notifications: a child that fails gives one note, not a second one for its workspace parent', () => {
  const raw = body()
  const child = raw.tasks[1] as { reason: string; state: Record<string, unknown> }
  child.reason = 'failed: X'
  child.state = { ...child.state, status: 'FAILED', waiting: null }
  ;(raw.tasks[0] as { reason: string }).reason = 'child app: failed: X'
  const tasks = toTasks(raw)
  const before = seenOf(tasks)
  before['p00000000001'] = { status: 'RUNNING', section: 'running', reason: 'REPOS' }
  before['c00000000001'] = { status: 'RUNNING', section: 'running', reason: 'SPEC' }
  expect(notes(before, tasks, new Set()).map(n => n.text)).toEqual(['app/C-1 failed: failed: X'])
})

test('actions only fill the prompt', () => {
  const tasks = toTasks(body())
  expect(resumeFill(tasks[1]!)).toBe('/tempo:resume C-1 ')
  expect(followUpFill(tasks[3]!)).toBe('/tempo:resume T-3 fix PR #7: CI red; criteria not met: AC-2 FAIL. ')
})

test("a task's repo is the folder that holds its .tempo/", () => {
  const tasks = toTasks(body())
  expect(tasks.map(t => t.repo)).toEqual(['/ws', '/app', '/r', '/r'])
  expect(repoOf('/a/b/.tempo/T-1/')).toBe('/a/b')
  expect(repoOf('/a/b/.tempo/T-1')).toBe('/a/b')
})

test("an action fills the prompt only for a task whose .tempo/ is in the session's folder; another's says where to run it", () => {
  const tasks = toTasks(body())
  const t2 = tasks[2]!
  expect(isHere(t2, '/r')).toBe(true)
  expect(isHere(t2, '/r/')).toBe(true)
  expect(isHere(t2, '/app')).toBe(false)
  expect(isHere(t2, '/')).toBe(false) // a folder above is not here: resume reads .tempo/ in the session's folder
  expect(isHere({ repo: '/r/sub' }, '/r')).toBe(false) // nor a folder below
  expect(isHere(t2, '')).toBe(false) // the session's folder unknown: never fill
  expect(runIn(t2, resumeFill(t2, tasks))).toBe('open a session in /r and run /tempo:resume T-2')
  const meta = { at: 1, error: '', isMissing: false, source: 'cli' as const, here: '/r' }
  expect(describe(tasks, meta, 'r/T-2')).toContain('\nResume with /tempo:resume T-2 [answer]')
  const away = describe(tasks, { ...meta, here: '/app' }, 'r/T-2')
  expect(away).not.toContain('Resume with')
  expect(away).toContain('\nTo resume it, open a session in /r and run /tempo:resume T-2 [answer]')
})

test("a workspace child's actions go through its parent, which runs its children (resume 6.1)", () => {
  const tasks = toTasks(body())
  const c1 = tasks[1]!
  expect(driver(c1, tasks).task).toBe('W-1')
  expect(driver(tasks[2]!, tasks).task).toBe('T-2')
  expect(resumeFill(c1, tasks)).toBe('/tempo:resume W-1 ')
  const done = { ...c1, status: 'DONE', prs: [{ url: URL7, number: '7', trouble: ['CI red'], liveState: 'OPEN', unverified: false }] }
  // a follow-up fixes the child's own PR, in the child's folder (resume 3.10.7 needs the PR; the parent has none)
  expect(followUpFill(done)).toBe('/tempo:resume C-1 fix PR #7: CI red. ')
  const meta = { at: 1, error: '', isMissing: false, source: 'cli' as const, here: '/ws' }
  expect(describe(tasks, meta, 'app/C-1')).toContain('\nResume with /tempo:resume W-1 [answer] (its parent ws/W-1 runs it)')
  expect(describe(tasks, { ...meta, here: '/app' }, 'app/C-1')).toContain('\nTo resume it, open a session in /ws and run /tempo:resume W-1 [answer] (its parent ws/W-1 runs it)')
})

test('the tool text lists by section and details one task', () => {
  const tasks = toTasks(body())
  const meta = { at: 1, error: '', isMissing: false, source: 'cli' as const, here: '' }
  const all = describe(tasks, meta)
  expect(all.split('\n')[0]).toBe('NEEDS YOU')
  expect(all).toContain('  - app/C-1 SPEC/WAITING-ON-JORGE')
  expect(describe(tasks, meta, 'C-1')).toContain('Waiting on: .tempo/C-1/esc-1.md\nWhich way?')
  expect(describe(tasks, meta, 'X-9')).toContain('No listed TEMPO task X-9')
  expect(describe([], { ...meta, isMissing: true })).toContain('tempo_dash.py was not found')
  expect(describe([], { ...meta, at: 0 })).toContain('no read yet')
})

test('a task is found by <project>/<id>, and a bare id two projects share names both', () => {
  const tasks = toTasks(body())
  const twin = { ...tasks[3]!, tag: 'e00000000001', checkout: 'other', dir: '/other/.tempo/T-3' }
  const both = [...tasks, twin]
  const meta = { at: 1, error: '', isMissing: false, source: 'cli' as const, here: '' }
  expect(findTasks(both, 'other/T-3').map(t => t.tag)).toEqual(['e00000000001'])
  expect(findTasks(both, 'r/T-3').map(t => t.tag)).toEqual(['d00000000001'])
  expect(findTasks(both, 'T-3').length).toBe(2)
  expect(describe(both, meta, 'T-3')).toBe('T-3 is in several projects: r/T-3, other/T-3. Name one as <project>/<id>.')
  expect(describe(both, meta, 'other/T-3').split('\n')[0]).toContain('other/T-3 ')
  expect(describe(both, meta, 'nope/T-3')).toContain('Listed: ws/W-1, app/C-1, r/T-2, r/T-3, other/T-3.')
  expect(describe(tasks, meta, 'W-1')).toContain('Children: app/C-1 ')
})

test('open PRs keep the merge order the script gave', () => {
  const prs = toPrs({ asked: 2, answered: 1, prs: [
    { url: URL7, repo: 'o/app', number: 7, task: 'T-3', tag: 'd', depth: 0, live: { state: 'OPEN', checks: { pending: 1 } }, trouble: [], unverified: false },
    { url: 'u8', repo: 'o/app', number: 8, task: 'T-3', tag: 'd', depth: 1, live: { error: 'HTTP 502' }, trouble: [], unverified: true },
  ] }, 5)
  expect(prs.rows.map(r => [r.number, r.depth, r.what, r.unverified])).toEqual([['7', 0, 'CI pending', false], ['8', 1, 'state unknown', true]])
  expect([prs.asked, prs.answered, prs.at]).toEqual([2, 1, 5])
})

test('look: an icon, a word and a tone per state, after the Ships panel', () => {
  expect(look({ status: 'RUNNING', section: 'running', reason: 'BUILD' })).toEqual({ icon: '●', word: 'running', tone: 'suggestion' })
  expect(look({ status: 'RUNNING', section: 'needs', reason: 'session gone: resume it' }).word).toBe('stalled')
  // a workspace parent still runs; one of its children waits on Jorge
  expect(look({ status: 'RUNNING', section: 'needs', reason: 'child api: waiting on you: esc-1.md' })).toEqual({ icon: '●', word: 'a child needs you', tone: 'warning' })
  expect(look({ status: 'WAITING-ON-JORGE', section: 'needs', reason: '' }).icon).toBe('■')
  expect(look({ status: 'FAILED', section: 'needs', reason: '' }).tone).toBe('error')
  expect(look({ status: 'DONE', section: 'done', reason: '' }).icon).toBe('✔')
  expect(look({ status: 'DONE', section: 'needs', reason: '' }).icon).toBe('!')
})

test('since reads tempo_state.py local times', () => {
  const now = new Date(2026, 11, 17, 12, 5).getTime()
  expect(since('2026-12-17 12:01', now)).toBe('4m')
  expect(since('2026-12-17 10:00', now)).toBe('2h05m')
  expect(since('2026-12-14 12:00', now)).toBe('3d')
  expect(since('', now)).toBe('')
})

test('factOf: stage and time while running, the PR once done, else the state', () => {
  const now = new Date(2026, 11, 17, 12, 5).getTime()
  const base = toTasks({ tasks: [{ tag: 'a', task: 'T-1', dir: '/r/.tempo/T-1', checkout: 'r', section: 'running', reason: 'BUILD', state: { stage: 'BUILD', status: 'RUNNING', stage_since: '2026-12-17 12:00' } }] })[0]!
  expect(factOf(base, now)).toEqual({ text: 'BUILD · 5m', tone: undefined })
  const pr = { url: URL7, number: '7', trouble: ['CI red'], liveState: 'OPEN', unverified: false }
  expect(factOf({ ...base, status: 'DONE', section: 'needs', prs: [pr] }, now)).toEqual({ text: 'PR #7 · CI red', tone: 'error' })
  expect(factOf({ ...base, status: 'DONE', section: 'done', prs: [] }, now)).toEqual({ text: 'done', tone: undefined })
  // under NEEDS YOU for an unmet criterion, a fine PR would hide why: the state's word shows instead
  const fine = { ...pr, trouble: [], liveState: 'MERGED' }
  expect(factOf({ ...base, status: 'DONE', section: 'needs', reason: 'done, with criteria 5/6: AC-3', prs: [fine] }, now)).toEqual({ text: 'done, with work left', tone: 'error' })
  expect(factOf({ ...base, status: 'DONE', section: 'done', prs: [fine] }, now)).toEqual({ text: 'PR #7 · merged', tone: 'success' })
  expect(noteOf({ ...base, reason: 'BUILD' })).toBe('')
  expect(noteOf({ ...base, section: 'needs', reason: 'waiting on you: esc-1.md' })).toBe('waiting on you: esc-1.md')
})

test('prFact and whatTone color what GitHub said', () => {
  expect(prFact({ url: URL7, number: '7', trouble: [], liveState: 'MERGED', unverified: false })).toEqual({ text: 'merged', tone: 'success' })
  expect(prFact({ url: URL7, number: '7', trouble: [], liveState: 'OPEN', unverified: true }).text).toBe('open?')
  expect(whatTone('CI red', [])).toBe('error')
  expect(whatTone('draft, CI pending', [])).toBe('warning')
  expect(whatTone('CI green', [])).toBe('success')
  expect(whatTone('CI green', ['conflict'])).toBe('error')
})
