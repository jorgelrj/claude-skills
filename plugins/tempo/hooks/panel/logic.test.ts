import { expect, test } from 'claude-code/testing'

import {
  barText,
  campaignNote,
  campaignNotes,
  campaignTab,
  clockAt,
  limitText,
  needsSeen,
  nodeLook,
  nodeText,
  toCampaigns,
  untilText,
  usageText,
  whenAt,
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
  hiddenText,
  inProject,
  isHere,
  panelArgs,
  projectTasks,
  repoOf,
  resumeFill,
  runIn,
  seenOf,
  findTasks,
  label,
  statusText,
  toPrs,
  toTasks,
  toWaits,
  topLevel,
  waitLine,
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

test('a PR GitHub marks CONFLICTING shows as a conflict whatever its merge state says', () => {
  const b = body()
  const row = b.tasks[3] as unknown as { pr_live: Record<string, unknown> }
  row.pr_live = { [URL7]: { state: 'OPEN', checks: { pass: 1 }, mergeStateStatus: 'UNKNOWN', mergeable: 'CONFLICTING', unverified: false } }
  expect(toTasks(b)[3]?.prs[0]?.trouble).toEqual(['conflict'])
  row.pr_live = { [URL7]: { state: 'OPEN', checks: { pass: 1 }, mergeStateStatus: 'BEHIND', mergeable: 'MERGEABLE', unverified: false } }
  expect(toTasks(b)[3]?.prs[0]?.trouble).toEqual(['behind its base'])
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
  expect(look({ status: 'RUNNING', section: 'needs', reason: 'session gone: resume or drop it' }).word).toBe('stalled')
  // a workspace parent still runs; one of its children waits on Jorge
  expect(look({ status: 'RUNNING', section: 'needs', reason: 'child api: waiting on you: esc-1.md' })).toEqual({ icon: '●', word: 'a child needs you', tone: 'warning' })
  expect(look({ status: 'WAITING-ON-JORGE', section: 'needs', reason: '' }).icon).toBe('■')
  expect(look({ status: 'FAILED', section: 'needs', reason: '' }).tone).toBe('error')
  expect(look({ status: 'DONE', section: 'done', reason: '' }).icon).toBe('✔')
  expect(look({ status: 'DONE', section: 'needs', reason: '' }).icon).toBe('!')
})

test('look: dropped', () => {
  expect(look({ status: 'DROPPED', section: 'done', reason: 'dropped: done in PR #9' })).toEqual({ icon: '○', word: 'dropped', tone: 'suggestion' })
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

// The body of `tempo_dash.py campaigns --json`, in the shape tempo_campaign.py's status_body gives (contract section 5).
function campaignBody() {
  const node = (id: string, status: string, wave: number, extra: Record<string, unknown> = {}) => ({
    id, key: id, ticket: id, title: `Node ${id}`, flow: 'feature', lane: 'M', heavy: false, weight: 2, wave, status, reason: '',
    waits_on: [], blocked_by: null, retries: 0, task: id, task_dir: `/repo/.tempo/${id}`, stage: 'BUILD', prs: [], question: null,
    started: null, ended: null, minutes: null, usd: null, estimate_hours: 2.0, on_critical_path: false, ...extra,
  })
  return {
    version: 1,
    at: 1765000000.0,
    campaigns: [
      {
        id: 'av-sprint-42', title: 'AV sprint 42', repo: '/repo', plan: '/repo/.tempo/campaigns/av-sprint-42/plan.json',
        plan_md: '/repo/.tempo/campaigns/av-sprint-42/plan.md', summary: null, state: 'RUNNING', reason: '', hold: 'memory: 6% free (min 10)',
        started: 1764990000.0, ended: null, elapsed_hours: 2.8,
        counts: { total: 12, done: 4, running: 2, waiting: 1, needs_you: 2, pending: 4, ready: 0, failed: 0, blocked_by: 0, skipped: 1 },
        progress: 0.42, weight: { used: 4, max: 6 }, fleet: { busy: 2, cap: 3 }, usd: 12.4, caps: { max_usd: 50, max_hours: null },
        eta: 1765020000.0, eta_hours: 5.5, critical_path: ['AV-100', 'AV-101'],
        waves: [
          [node('AV-100', 'DONE', 0, { prs: [{ url: 'https://github.com/o/r/pull/12', state: 'OPEN', ci: 'green' }], on_critical_path: true })],
          [
            node('AV-101', 'WAITING', 1, { reason: 'GATE-SPEC', question: '/repo/.tempo/AV-101/esc-1.md', waits_on: [{ id: 'AV-100', kind: 'after-pr', met: true, why: '' }] }),
            node('AV-102', 'PENDING', 1, { waits_on: [{ id: 'AV-100', kind: 'after-merge', met: false, why: 'waits for your merge' }] }),
            { title: 'no id: skipped' },
          ],
        ],
        needs_you: [
          { node: 'AV-101', key: 'AV-101', kind: 'question', text: 'AV-101 waits at GATE-SPEC', question: '/repo/.tempo/AV-101/esc-1.md', pr: null,
            actions: [{ label: 'Answer', fill: '/tempo:campaign answer av-sprint-42 AV-101 ' }] },
          { node: 'AV-100', key: 'AV-100', kind: 'merge', text: 'AV-102 waits for your merge of PR #12', question: null, pr: 'https://github.com/o/r/pull/12',
            actions: [{ label: 'Resume', fill: '/tempo:campaign resume av-sprint-42 AV-100' }, { label: 'broken' }] },
        ],
      },
      { title: 'no id: skipped' },
    ],
  }
}

test('campaigns keep the engine verdicts, its need order and its waves', () => {
  const [c, ...rest] = toCampaigns(campaignBody())
  expect(rest).toEqual([])
  expect(c?.id).toBe('av-sprint-42')
  expect([c?.done, c?.total, c?.weightUsed, c?.weightMax, c?.usd, c?.eta]).toEqual([5, 12, 4, 6, 12.4, 1765020000])
  expect(c?.waves.map(w => w.map(n => n.id))).toEqual([['AV-100'], ['AV-101', 'AV-102']])
  expect(c?.waves[0]?.[0]?.prs).toEqual([{ url: 'https://github.com/o/r/pull/12', number: '12', state: 'OPEN', ci: 'green' }])
  expect(c?.waves[1]?.[1]?.waitsOn).toEqual([{ id: 'AV-100', kind: 'after-merge', met: false, why: 'waits for your merge' }])
  expect(c?.needs.map(n => n.kind)).toEqual(['question', 'merge'])
  expect(c?.needs[1]?.actions).toEqual([{ label: 'Resume', fill: '/tempo:campaign resume av-sprint-42 AV-100' }]) // a half action is dropped
  expect(toCampaigns(null)).toEqual([])
  expect(toCampaigns({ campaigns: 'no', error: 'tempo_campaign.py is missing' })).toEqual([])
})

test('a campaign reads as one bar line, a note when it holds, and a tab label', () => {
  const [c] = toCampaigns(campaignBody())
  if (!c) throw new Error('no campaign')
  expect(barText(c)).toBe(`[####------] 5/12  ETA ${clockAt(1765020000)}  w4/6`)
  expect(barText({ ...c, etaLow: 1765020000, etaHigh: 1765023600 })).toBe(`[####------] 5/12  ETA ${clockAt(1765020000)}-${clockAt(1765023600)}  w4/6`)
  expect(barText({ done: 0, total: 0, eta: null, weightUsed: 0, weightMax: 6 })).toBe('[----------] 0/0  ETA -  w0/6')
  expect(barText({ done: 3, total: 3, eta: null, weightUsed: 0, weightMax: 6 }, 4)).toBe('[####] 3/3  ETA -  w0/6')
  expect(barText(c, 10, 1765020000 - 3600)).toBe(`[####------] 5/12  ETA ${clockAt(1765020000)}  w4/6`) // within 20 h: HH:MM
  expect(barText(c, 10, 1765020000 - 21 * 3600)).toBe(`[####------] 5/12  ETA ${whenAt(1765020000, 1765020000 - 21 * 3600)}  w4/6`)
  expect(barText(c, 10, 1765020000 - 21 * 3600)).toMatch(/ETA [A-Z][a-z]{2} \d\d [A-Z][a-z]{2} \d\d:\d\d {2}w/) // 20 h or more ahead: weekday and date
  expect(clockAt(null)).toBe('-')
  expect(clockAt(1765020000)).toMatch(/^\d\d:\d\d$/)
  expect(campaignNote(c)).toBe('new starts held: memory: 6% free (min 10)')
  expect(campaignNote({ state: 'CAPPED', reason: 'cap: max_usd 50 reached ($51.20)', hold: null })).toBe('capped: cap: max_usd 50 reached ($51.20)')
  expect(campaignNote({ state: 'RUNNING', reason: '', hold: null })).toBe('')
  expect(campaignTab([c])).toBe('Campaign 5/12 · 2 !')
  expect(campaignTab([{ ...c, needs: [] }, { ...c, needs: [] }])).toBe('Campaign 10/24')
})

test('a node in its wave: status word, key, and each PR as #n ci', () => {
  const [c] = toCampaigns(campaignBody())
  const [done] = c?.waves[0] ?? []
  const [waiting] = c?.waves[1] ?? []
  if (!done || !waiting) throw new Error('no node')
  expect(nodeText(done)).toBe('done AV-100 #12 green')
  expect(nodeText(waiting)).toBe('waiting AV-101')
  expect(nodeText({ ...done, prs: [{ url: 'u/7', number: '7', state: 'MERGED', ci: 'green' }, { url: 'u/8', number: '8', state: 'OPEN', ci: '-' }] })).toBe('done AV-100 #7 merged #8')
  expect(nodeLook('FAILED').tone).toBe('error')
  expect(nodeLook('PAUSED')).toEqual({ icon: '◌', word: 'paused', tone: 'warning' })
  expect(nodeLook('WAITING').tone).toBe('warning')
  expect(nodeLook('CI-WAIT').tone).toBe('suggestion')
  expect(nodeLook('PENDING').tone).toBeUndefined()
  expect(nodeLook('').word).toBe('?')
})

test('campaign notes: none on the first read, one per new need by campaign, node and kind', () => {
  const list = toCampaigns(campaignBody())
  expect(campaignNotes(null, list)).toEqual([])
  expect(campaignNotes(needsSeen(list), list)).toEqual([])
  const before = needsSeen(list)
  before.delete('av-sprint-42/AV-101/question')
  expect(campaignNotes(before, list)).toEqual([{ key: 'campaign-av-sprint-42/AV-101/question', text: 'campaign av-sprint-42: AV-101 waits at GATE-SPEC' }])
})

test('a campaign keeps the usage limit it waits on and the last usage reading', () => {
  const [c] = toCampaigns(campaignBody())
  if (!c) throw new Error('no campaign')
  expect(c.limit).toBeNull()
  expect(c.usage).toEqual({ state: 'none', ageS: null, oneAtATime: false, fiveHour: null, sevenDay: null })
  const body = campaignBody()
  Object.assign(body.campaigns[0]!, {
    state: 'LIMIT',
    limit: { window: 'five_hour', used_pct: 96.4, resets_at: 1765004500, reason: 'usage five_hour 96% (max 95); resumes at 15:00', source: 'usage', since: 1765000000 },
    usage: { state: 'stale', age_s: 42, one_at_a_time: true, five_hour: { used_pct: 96.4, resets_at: 1765004500, age_s: 42, source: 'statusline' }, seven_day: null },
  })
  const [l] = toCampaigns(body)
  expect(l?.limit).toEqual({ window: 'five_hour', usedPct: 96.4, resetsAt: 1765004500, reason: 'usage five_hour 96% (max 95); resumes at 15:00', source: 'usage' })
  expect(l?.usage.fiveHour).toEqual({ usedPct: 96.4, resetsAt: 1765004500, ageS: 42, source: 'statusline' })
  expect(l?.usage.sevenDay).toBeNull()
  expect(l?.usage.oneAtATime).toBe(true)
})

test('a usage limit reads as its window, percentage, reset time and countdown; usage as the status line shows it', () => {
  const now = 1765000000
  const five = { window: 'five_hour', usedPct: 96.4, resetsAt: now + 4320, reason: 'r', source: 'usage' }
  expect(limitText({ state: 'LIMIT', limit: five }, now)).toBe(`5h window 96% · resets ${clockAt(now + 4320)} (in 1h 12m) · resumes by itself`)
  expect(limitText({ state: 'PAUSED', limit: five }, now)).toBe(`a usage limit holds too: 5h window 96% · resets ${clockAt(now + 4320)} (in 1h 12m)`)
  const account = { window: 'account', usedPct: null, resetsAt: now + 2400, reason: 'r', source: 'fleet' }
  expect(limitText({ state: 'LIMIT', limit: account }, now)).toBe(`account usage limit · resets ${clockAt(now + 2400)} (in 40m) · resumes by itself`)
  expect(limitText({ state: 'LIMIT', limit: { ...account, resetsAt: null } }, now)).toBe('account usage limit · reset unknown · resumes by itself')
  expect(limitText({ state: 'RUNNING', limit: null }, now)).toBe('')
  // the weekly window: days away, so the weekday and date come too
  const week = { window: 'seven_day', usedPct: 95, resetsAt: now + 3 * 86400 + 7200, reason: 'r', source: 'usage' }
  expect(limitText({ state: 'LIMIT', limit: week }, now)).toMatch(/^7d window 95% · resets (Sun|Mon|Tue|Wed|Thu|Fri|Sat) \d\d [A-Z][a-z]{2} \d\d:\d\d \(in 3d 2h\) · resumes by itself$/)
  expect(whenAt(now + 3600, now)).toBe(clockAt(now + 3600))
  expect(whenAt(null, now)).toBe('-')
  expect(untilText(now - 5, now)).toBe('now')
  expect(untilText(now + 30, now)).toBe('in 1m')

  const fresh = { state: 'fresh', ageS: 120, oneAtATime: false, fiveHour: { usedPct: 42, resetsAt: now + 3600, ageS: 120, source: 'statusline' }, sevenDay: { usedPct: 59.4, resetsAt: null, ageS: 300, source: 'stream' } }
  expect(usageText(fresh, now)).toBe(`usage 5h 42% @${clockAt(now + 3600)} · 7d 59% · read 2 min ago`)
  expect(usageText({ ...fresh, state: 'stale', ageS: 1320, oneAtATime: true }, now)).toBe(`usage 5h 42% @${clockAt(now + 3600)} · 7d 59% · read 22 min ago: unknown now, one node at a time`)
  // stale, but admission does not apply the rule (usage rules off, or stale past hold_max_minutes): no such claim
  expect(usageText({ ...fresh, state: 'stale', ageS: 1320, oneAtATime: false }, now)).toBe(`usage 5h 42% @${clockAt(now + 3600)} · 7d 59% · read 22 min ago: unknown now`)
  expect(usageText({ state: 'none', ageS: null, oneAtATime: false, fiveHour: null, sevenDay: null }, now)).toBe('')
})

test('campaign notes: one when a campaign turns LIMIT or PAUSED, and one when it runs again', () => {
  const [c] = toCampaigns(campaignBody())
  if (!c) throw new Error('no campaign')
  const running = needsSeen([c])
  const limited = { ...c, state: 'LIMIT', reason: 'usage five_hour 96% (max 95); resumes at 15:00' }
  expect(campaignNotes(running, [limited])).toEqual([
    { key: 'campaign-av-sprint-42#LIMIT', text: 'campaign av-sprint-42 waits out a usage limit: usage five_hour 96% (max 95); resumes at 15:00; it resumes by itself' },
  ])
  expect(campaignNotes(needsSeen([limited]), [limited])).toEqual([]) // once
  const back = { ...c, state: 'RUNNING', reason: 'resumed: the five_hour window reset' }
  expect(campaignNotes(needsSeen([limited]), [back])).toEqual([
    { key: 'campaign-av-sprint-42#RUNNING', text: 'campaign av-sprint-42 running again: resumed: the five_hour window reset' },
  ])
  const paused = { ...c, state: 'PAUSED', reason: 'paused by you' }
  expect(campaignNotes(running, [paused])).toEqual([{ key: 'campaign-av-sprint-42#PAUSED', text: 'campaign av-sprint-42 paused: paused by you' }])
  // ORPHANED and CAPPED get their note from their need; a campaign not seen before gets none for its state
  expect(campaignNotes(running, [{ ...c, state: 'CAPPED' }])).toEqual([])
  expect(campaignNotes(new Set(['other#RUNNING']), [{ ...c, needs: [] }])).toEqual([])
})

test('panelArgs splits --all from an id', () => {
  expect(panelArgs('')).toEqual({ all: false, id: '' })
  expect(panelArgs('   ')).toEqual({ all: false, id: '' })
  expect(panelArgs('--all')).toEqual({ all: true, id: '' })
  expect(panelArgs('app/C-1')).toEqual({ all: false, id: 'app/C-1' })
  expect(panelArgs('--all C-1')).toEqual({ all: true, id: 'C-1' })
  expect(panelArgs('C-1 --all')).toEqual({ all: true, id: 'C-1' })
  expect(panelArgs('  --all   app/C-1 ')).toEqual({ all: true, id: 'app/C-1' })
  expect(panelArgs('--allx')).toEqual({ all: false, id: '--allx' })
})

test('hiddenText counts hidden tasks and those that need you', () => {
  expect(hiddenText(0, 0)).toBe('')
  expect(hiddenText(1, 0)).toBe('+1 in other projects')
  expect(hiddenText(3, 1)).toBe('+3 in other projects, 1 needs you')
})

test('inProject, projectTasks and hiddenText', () => {
  const tasks = toTasks(body()) // W-1 in /ws with child C-1 in /app; T-2 (running) and T-3 (needs) in /r
  const tags = (r: { task: string }[]) => r.map(t => t.task)
  const ws = projectTasks(tasks, '/ws', 'here')
  expect(tags(ws.shown)).toEqual(['W-1', 'C-1'])
  expect([ws.hidden, ws.hiddenNeeds]).toEqual([2, 1])
  expect(hiddenText(ws.hidden, ws.hiddenNeeds)).toBe('+2 in other projects, 1 needs you')
  const app = projectTasks(tasks, '/app', 'here')
  expect(tags(app.shown)).toEqual(['C-1'])
  expect([app.hidden, app.hiddenNeeds]).toEqual([3, 1]) // W-1 is hidden once, but it needs you only through C-1, which is shown
  const r = projectTasks(tasks, '/r/', 'here')
  expect(tags(r.shown)).toEqual(['T-2', 'T-3'])
  expect([r.hidden, r.hiddenNeeds]).toEqual([1, 1]) // C-1 counts through W-1
  expect(projectTasks(tasks, '/nowhere', 'here')).toEqual({ shown: [], hidden: 3, hiddenNeeds: 2 }) // C-1 is hidden with W-1, so W-1's wait is real
  expect(projectTasks(tasks, '/ws', 'all')).toEqual({ shown: tasks, hidden: 0, hiddenNeeds: 0 })
  expect(projectTasks(tasks, '', 'here')).toEqual({ shown: tasks, hidden: 0, hiddenNeeds: 0 })
  expect(projectTasks([], '/ws', 'here')).toEqual({ shown: [], hidden: 0, hiddenNeeds: 0 })
  expect(inProject(tasks[2]!, tasks, '')).toBe(true)
})

test('inProject shows a child of a here-workspace, isHere does not', () => {
  const tasks = toTasks(body())
  const child = tasks[1]!
  expect(isHere(child, '/ws')).toBe(false) // Resume and Follow-up stay strict
  expect(inProject(child, tasks, '/ws')).toBe(true) // its driver W-1 is here
  expect(inProject(child, tasks, '/app')).toBe(true)
  expect(inProject(child, tasks, '/r')).toBe(false)
  expect(inProject(child, [child], '/ws')).toBe(false) // a parent outside the list is not known
})

test('waitLine: quiet when nothing waits, one item and a count when several do, unread records said', () => {
  const item = { where: 'campaign c-1/A', what: 'question at SPEC: Which way?', from: 'you', file: '/r/esc-1.md', since: 1000, answer: '/tempo:campaign answer c-1 A <answer>', in: '/r' }
  const line = (items: unknown[], unreadable: unknown[] = []) => waitLine(toWaits({ waiting: { items, unreadable } }), 1000 + 125 * 60)
  expect(waitLine(toWaits({}), 0)).toBeUndefined() // an older dashboard server
  expect(line([])).toBeUndefined()
  expect(line([item])).toBe('waits on you: campaign c-1/A (2h 5m): question at SPEC: Which way? · /tempo:campaign answer c-1 A <answer>')
  expect(line([{ ...item, id: 'A-7', who: 'person' }])).toContain('waits on you: A-7 campaign c-1/A (2h 5m)')
  expect(line([{ ...item, who: 'session' }])).toBeUndefined() // the campaign's session answers it
  expect(line([item, item, item])).toContain(' · +2 more: /tempo:waiting')
  expect(line([], [{ where: 'fleet', why: 'x' }])).toBe('1 record could not be read: /tempo:waiting')
})
