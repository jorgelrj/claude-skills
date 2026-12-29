// Pure functions of the TEMPO panel: tempo_dash.py's JSON in, rows, texts and notifications out.
// tempo_dash.py decides each task's section (needs, running, done) and reason; nothing here judges a task again.

import type {
  Campaign,
  CampaignLimit,
  CampaignNeed,
  CampaignNode,
  CampaignUsage,
  CampaignWindow,
  PanelMeta,
  PanelPr,
  PanelPrRow,
  PanelPrs,
  PanelSection,
  PanelTask,
} from '../../types'

export const SECTIONS: readonly [PanelSection, string][] = [
  ['needs', 'NEEDS YOU'],
  ['running', 'RUNNING'],
  ['done', 'DONE'],
]

type Obj = Record<string, unknown>
const obj = (v: unknown): Obj => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Obj) : {})
const str = (v: unknown): string => (typeof v === 'string' ? v : v == null ? '' : String(v))
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : [])
const trim = (p: string): string => p.replace(/\/+$/, '')

export function prNumber(url: string): string {
  const m = /(\d+)\s*$/.exec(url)
  return m?.[1] ?? '?'
}

// The PRs not recorded MERGED or CLOSED; a missing state is open, as tempo_state.py reads it.
function openPrs(state: Obj, live: Obj): PanelPr[] {
  const prs = Array.isArray(state.prs) ? state.prs : state.pr ? [{ url: state.pr }] : []
  return prs
    .map(obj)
    .filter(e => str(e.url) && !['MERGED', 'CLOSED'].includes(str(e.state) || 'OPEN'))
    .map(e => {
      const url = str(e.url)
      const look = obj(live[url])
      const checks = obj(look.checks)
      const trouble: string[] = []
      if (str(look.state) === 'OPEN') {
        if (Number(checks.fail) > 0) trouble.push('CI red')
        if (look.mergeStateStatus === 'DIRTY' || look.mergeable === 'CONFLICTING') trouble.push('conflict')
        else if (look.mergeStateStatus === 'BEHIND') trouble.push('behind its base')
        if (look.reviewDecision === 'CHANGES_REQUESTED') trouble.push('changes requested')
      }
      return {
        url,
        number: prNumber(url),
        trouble,
        liveState: str(look.state) || null,
        unverified: Object.keys(look).length > 0 && look.unverified !== false,
      }
    })
}

const SECTION_OF: Record<string, PanelSection> = { needs: 'needs', running: 'running', done: 'done' }

// The body of `tempo_dash.py list --json` (or /api/tasks) as panel rows. A malformed row is skipped, never thrown on.
export function toTasks(body: unknown): PanelTask[] {
  const rows = list(obj(body).tasks).map(obj)
  const byDir = new Map(rows.map(t => [trim(str(t.dir)), str(t.tag)]))
  const parent = new Map<string, string>()
  for (const t of rows) {
    for (const ch of Object.values(obj(obj(t.state).children))) {
      const kid = byDir.get(trim(str(obj(ch).folder)))
      if (kid && kid !== str(t.tag)) parent.set(kid, str(t.tag))
    }
  }
  const out: PanelTask[] = []
  for (const t of rows) {
    const s = obj(t.state)
    const c = obj(t.criteria)
    if (!str(t.tag) || !str(t.task)) continue
    out.push({
      tag: str(t.tag),
      task: str(t.task),
      dir: str(t.dir),
      repo: repoOf(str(t.dir)),
      checkout: str(t.checkout),
      title: str(s.title),
      stage: str(s.stage),
      status: str(s.status),
      section: SECTION_OF[str(t.section)] ?? 'running',
      reason: str(t.reason),
      flow: str(s.flow),
      lane: str(s.lane),
      autopilot: s.autopilot === true,
      next: str(s.next),
      waiting: str(s.waiting),
      waitingText: str(t.waiting_text).split('\n').slice(0, 8).join('\n'),
      criteria: c.total ? `${str(c.met)}/${str(c.total)}` : '',
      unmet: list(c.unmet).map(str),
      issues: list(t.issues).map(i => str(obj(i).text)).filter(Boolean),
      prs: openPrs(s, obj(t.pr_live)),
      parent: parent.get(str(t.tag)) ?? null,
      stageSince: str(s.stage_since),
    })
  }
  return out
}

export function toPrs(body: unknown, at: number): PanelPrs {
  const b = obj(body)
  const rows: PanelPrRow[] = list(b.prs).map(obj).map(r => {
    const l = obj(r.live)
    const c = obj(l.checks)
    const state = str(l.state)
    const what = l.error && !state
      ? 'state unknown'
      : state === 'OPEN'
        ? Number(c.fail) > 0 ? 'CI red' : Number(c.pending) > 0 ? 'CI pending' : 'CI green'
        : state.toLowerCase()
    return {
      url: str(r.url),
      repo: str(r.repo),
      number: str(r.number),
      task: str(r.task),
      tag: str(r.tag),
      depth: Math.max(0, Math.min(6, Number(r.depth) || 0)),
      what: (l.isDraft ? 'draft, ' : '') + what,
      trouble: list(r.trouble).map(str),
      unverified: r.unverified === true,
    }
  })
  return { at, error: '', rows, asked: Number(b.asked) || 0, answered: Number(b.answered) || 0 }
}

export function topLevel(tasks: PanelTask[], section: PanelSection): PanelTask[] {
  const tags = new Set(tasks.map(t => t.tag))
  return tasks.filter(t => t.section === section && !(t.parent && tags.has(t.parent)))
}

export function childrenOf(tasks: PanelTask[], tag: string): PanelTask[] {
  return tasks.filter(t => t.parent === tag)
}

// A task as people read it: its project (the checkout's folder name) and its id. A T-NNN id is numbered per repo, so the
// id alone cannot say which project a task belongs to.
export function label(t: Pick<PanelTask, 'task' | 'checkout'>): string {
  return t.checkout ? `${t.checkout}/${t.task}` : t.task
}

// The tasks an id names: `<checkout>/<id>` (the label) names one task, a bare id or tag every task that carries it, so a
// T-NNN that two projects share comes back twice and the caller says so instead of picking one.
export function findTasks(tasks: PanelTask[], id: string): PanelTask[] {
  const want = id.trim()
  if (!want) return []
  if (want.includes('/')) return tasks.filter(x => label(x) === want)
  return tasks.filter(x => x.task === want || x.tag === want)
}

export function several(id: string, found: PanelTask[]): string {
  return `${id} is in several projects: ${found.map(label).join(', ')}. Name one as <project>/<id>.`
}

// The status line: what needs you and what runs; nothing when neither. Claude Code already shows the plugin's name in
// front of it, so it does not repeat TEMPO.
export function statusText(tasks: PanelTask[]): string | undefined {
  const needs = topLevel(tasks, 'needs')
  const running = topLevel(tasks, 'running').length
  if (!needs.length && !running) return undefined
  const parts = []
  if (needs.length) parts.push(`${needs.length} needs you` + (needs.length === 1 && needs[0] ? ` (${label(needs[0])})` : ''))
  if (running) parts.push(`${running} running`)
  return parts.join(' · ')
}

// What waits on a person, as `tempo_dash.py list --json` gives it under `waiting`: every session, fleet and campaign, the
// first one to act on first. `unread`: how many records could not be read. null when the body carries none.
export type Waits = { items: { where: string; what: string; since: number | null; answer: string }[]; unread: number; hasPr: boolean }

export function toWaits(body: unknown): Waits | null {
  const w = obj(body).waiting
  if (!w) return null
  const all = list(obj(w).items).map(obj)
  // what the session that runs a campaign or batch acts on is not the person's; the `waiting` command lists it apart
  const items = all.filter(i => i.who !== 'session').map(i => ({
    where: [str(i.id), str(i.where)].filter(Boolean).join(' '), what: str(i.what), since: numOrNull(i.since), answer: str(i.answer),
  }))
  return { items: items.filter(i => i.where), unread: list(obj(w).unreadable).length, hasPr: all.some(i => !!i.pr) }
}

// The line under each answer: the first wait, and how many more there are. undefined when nothing waits; records that
// could not be read are said, since "nothing waits" is then not known. Claude Code puts `tempo:` in front of it.
export function waitLine(w: Waits | null, now: number): string | undefined {
  if (!w) return undefined
  const unread = w.unread ? `${w.unread} record${w.unread > 1 ? 's' : ''} could not be read` : ''
  const first = w.items[0]
  if (!first) return unread ? `${unread}: /tempo:waiting` : undefined
  const min = first.since === null ? null : Math.max(0, Math.floor((now - first.since) / 60))
  const age = min === null ? '' : min < 60 ? ` (${min}m)` : min < 1440 ? ` (${Math.floor(min / 60)}h ${min % 60}m)` : ` (${Math.floor(min / 1440)}d)`
  const more = w.items.length - 1
  return [
    `waits on you: ${first.where}${age}: ${fit(first.what, 100)}`,
    first.answer,
    more ? `+${more} more: /tempo:waiting` : '',
    unread,
  ].filter(Boolean).join(' · ')
}

export type Seen = { status: string; section: PanelSection; reason: string }
export type Note = { key: string; text: string }

export function seenOf(tasks: PanelTask[]): Record<string, Seen> {
  const out: Record<string, Seen> = {}
  for (const t of tasks) out[t.tag] = { status: t.status, section: t.section, reason: t.reason }
  return out
}

// Notifications for changes seen while watching: none on the first read, none for a task seen for the first time, and
// no "waits on you" for a task this session runs (its own chat already asks). A workspace parent's session runs its
// children too. One child stop gives one note: a parent that moved to NEEDS YOU only because of a child (tempo_dash.py's
// reason "child X: ...") gives none when the child gave its own, or when this session runs that parent.
export function notes(prev: Record<string, Seen> | null, tasks: PanelTask[], owned: ReadonlySet<string>): Note[] {
  if (!prev) return []
  const out: Note[] = []
  const byTag = new Map(tasks.map(t => [t.tag, t]))
  const isMine = (t: PanelTask): boolean => {
    if (owned.has(trim(t.dir))) return true
    const up = t.parent ? byTag.get(t.parent) : undefined
    return up ? owned.has(trim(up.dir)) : false
  }
  // Parents a child already spoke for in this pass, by a note or by its owning session's own chat.
  const spoken = new Set<string>()
  const later: PanelTask[] = []
  for (const t of tasks) {
    const was = prev[t.tag]
    if (!was || (was.status === t.status && was.section === t.section && was.reason === t.reason)) continue
    const mine = isMine(t)
    if (t.status === 'WAITING-ON-JORGE' && was.status !== t.status) {
      if (!mine) out.push({ key: t.tag, text: `${label(t)} waits on you: ${t.reason}` })
      if (t.parent) spoken.add(t.parent)
    } else if (t.status !== was.status && ['DONE', 'FAILED', 'ABORTED', 'DROPPED'].includes(t.status)) {
      out.push({ key: t.tag, text: `${label(t)} ${t.status.toLowerCase()}: ${t.reason}` })
      if (t.parent) spoken.add(t.parent)
    } else if (t.section === 'needs' && was.section !== 'needs' && !(mine && t.status === 'WAITING-ON-JORGE')) {
      if (t.reason.startsWith('child ')) later.push(t)
      else {
        out.push({ key: t.tag, text: `${label(t)} needs you: ${t.reason}` })
        if (t.parent) spoken.add(t.parent)
      }
    }
  }
  for (const t of later) {
    if (spoken.has(t.tag) || isMine(t)) continue
    out.push({ key: t.tag, text: `${label(t)} needs you: ${t.reason}` })
  }
  return out
}

// The checkout (or workspace root) that holds a task: the folder above its `.tempo/<id>`.
export function repoOf(dir: string): string {
  const d = trim(dir)
  const m = /^(.*)\/\.tempo\/[^/]+$/.exec(d)
  return m?.[1] ?? d.split('/').slice(0, -2).join('/')
}

// Whether the task's `.tempo/` is in the session's own folder, compared by real path (the caller resolves both).
// /tempo:resume reads `.tempo/<id>` in the session's folder, and a T-NNN id repeats across repos, so an action filled
// for any other task would resume a different one. Not git's top folder: a task claimed in a subfolder lives there.
// An unknown session folder ('') matches nothing.
export function isHere(t: Pick<PanelTask, 'repo'>, here: string): boolean {
  return !!here && !!t.repo && trim(t.repo) === trim(here)
}

// Whether a task belongs to the session's project: its own `.tempo/` is in the session's folder, or the task that drives
// it is (a workspace child sits in the workspace root's project, whatever folder its repo is in). An unknown session
// folder ('') puts every task in the project. isHere stays strict: it alone guards Resume and Follow-up.
export function inProject(t: PanelTask, tasks: PanelTask[], here: string): boolean {
  return !here || isHere(t, here) || isHere(driver(t, tasks), here)
}

// The tasks the Tasks view lists: all of them when the scope is 'all' or the folder unknown, else the project's. The rest
// are counted in top-level tasks (the unit of the needs count), and how many of them need you.
export function projectTasks(
  tasks: PanelTask[],
  here: string,
  scope: 'here' | 'all',
): { shown: PanelTask[]; hidden: number; hiddenNeeds: number } {
  if (scope === 'all' || !here) return { shown: tasks, hidden: 0, hiddenNeeds: 0 }
  const shown: PanelTask[] = []
  const rest: PanelTask[] = []
  for (const t of tasks) (inProject(t, tasks, here) ? shown : rest).push(t)
  return {
    shown,
    hidden: SECTIONS.reduce((n, [key]) => n + topLevel(rest, key).length, 0),
    hiddenNeeds: topLevel(rest, 'needs').filter(t => !t.reason.startsWith('child ') || needsBelow(t, rest)).length,
  }
}

// Whether a task in `rest` that needs you sits under `t`: a workspace parent whose NEEDS YOU comes only from a child (the
// script's reason "child X: ...") is a hidden wait only when that child is hidden too.
function needsBelow(t: PanelTask, rest: PanelTask[], seen = new Set<string>()): boolean {
  if (seen.has(t.tag)) return false
  seen.add(t.tag)
  return childrenOf(rest, t.tag).some(k => k.section === 'needs' || needsBelow(k, rest, seen))
}

// The line under the tabs when other projects' tasks are not listed; nothing when none is hidden.
export function hiddenText(hidden: number, hiddenNeeds: number): string {
  if (!hidden) return ''
  return `+${hidden} in other projects` + (hiddenNeeds ? `, ${hiddenNeeds} needs you` : '')
}

// /tempo:panel's argument: `--all` anywhere sets the all-projects filter, the other words are the task id.
export function panelArgs(raw: string): { all: boolean; id: string } {
  const words = raw.split(/\s+/).filter(Boolean)
  return { all: words.includes('--all'), id: words.filter(w => w !== '--all').join(' ') }
}

// The task an action goes to: a workspace or split child is driven through its parent (orchestrator 6.6, resume 6.1),
// so the top of its parent chain, when the list holds it.
export function driver(t: PanelTask, tasks: PanelTask[]): PanelTask {
  let cur = t
  const seen = new Set<string>()
  while (cur.parent && !seen.has(cur.tag)) {
    seen.add(cur.tag)
    const up = tasks.find(x => x.tag === cur.parent)
    if (!up) break
    cur = up
  }
  return cur
}

// Where to run an action on another folder's task, instead of filling it.
export function runIn(t: Pick<PanelTask, 'repo'>, fill: string): string {
  return `open a session in ${t.repo} and run ${fill.trim()}`
}

// What the Resume and Follow-up actions put in the prompt box, filled only where its target is here (isHere). A child's
// Resume goes to its parent (driver), which runs its children. A Follow-up fixes the task's own PR (resume 3.10.7), so
// it stays on the task, a child included, in its own folder. Nothing runs until the person sends it.
export function resumeFill(t: PanelTask, tasks: PanelTask[] = []): string {
  return `/tempo:resume ${driver(t, tasks).task} `
}

export function followUpFill(t: PanelTask): string {
  const trouble = t.prs.filter(p => p.trouble.length).map(p => `PR #${p.number}: ${p.trouble.join(', ')}`)
  const unmet = t.unmet.length ? [`criteria not met: ${t.unmet.join(', ')}`] : []
  const cause = [...trouble, ...unmet].join('; ')
  return `/tempo:resume ${t.task} ${cause ? 'fix ' + cause + '. ' : ''}`
}

export function canResume(t: PanelTask): boolean {
  return t.status !== 'DONE' || t.section === 'needs'
}

export function fit(text: string, width: number): string {
  const w = Math.max(4, width)
  const one = text.replace(/\s+/g, ' ').trim()
  return one.length <= w ? one : one.slice(0, w - 1) + '…'
}

// The pane's look, after keel-ai's Ships panel: a colored icon per state and one fact at the right of each row.
export type Tone = 'suggestion' | 'warning' | 'success' | 'error'
export type Fact = { text: string; tone: Tone | undefined }

// A task's icon, word and color. A RUNNING task under NEEDS YOU is a workspace parent one of whose children needs you
// (tempo_dash.py's reason "child X: ..."), else one whose session is gone; a DONE one there has something left (a PR in
// trouble, an unmet criterion, a follow-up ready): `!`, as Ships marks a delivered ship that is stuck.
export function look(t: Pick<PanelTask, 'status' | 'section' | 'reason'>): { icon: string; word: string; tone: Tone } {
  switch (t.status) {
    case 'RUNNING':
      if (t.section !== 'needs') return { icon: '●', word: 'running', tone: 'suggestion' }
      return t.reason.startsWith('child ')
        ? { icon: '●', word: 'a child needs you', tone: 'warning' }
        : { icon: '◌', word: 'stalled', tone: 'warning' }
    case 'WAITING-ON-JORGE':
      return { icon: '■', word: 'waits on you', tone: 'warning' }
    case 'FAILED':
      return { icon: '✖', word: 'failed', tone: 'error' }
    case 'ABORTED':
      return { icon: '□', word: 'aborted', tone: 'warning' }
    case 'DROPPED':
      return { icon: '○', word: 'dropped', tone: 'suggestion' }
    case 'DONE':
      return t.section === 'needs' ? { icon: '!', word: 'done, with work left', tone: 'error' } : { icon: '✔', word: 'done', tone: 'success' }
    default:
      return { icon: '○', word: (t.status || '?').toLowerCase(), tone: 'suggestion' }
  }
}

// How long ago a tempo_state.py time ("YYYY-MM-DD HH:MM", local) was: "4m", "2h05m", "3d"; '' when it cannot be read.
export function since(at: string, now: number): string {
  const m = /^(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)/.exec(at)
  if (!m) return ''
  const then = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5])).getTime()
  const min = Math.max(0, Math.floor((now - then) / 60_000))
  if (min < 60) return `${min}m`
  if (min < 24 * 60) return `${Math.floor(min / 60)}h${String(min % 60).padStart(2, '0')}m`
  return `${Math.floor(min / 1440)}d`
}

// One PR as a short fact: what is wrong with it, else its state as GitHub last said.
export function prFact(p: PanelPr): Fact {
  const caveat = p.unverified ? '?' : ''
  if (p.trouble.length) return { text: p.trouble.join(', ') + caveat, tone: 'error' }
  if (p.liveState === 'MERGED') return { text: 'merged', tone: 'success' }
  if (p.liveState === 'CLOSED') return { text: 'closed', tone: 'error' }
  if (p.liveState === 'OPEN') return { text: 'open' + caveat, tone: undefined }
  return { text: 'not checked', tone: undefined }
}

// The tone of a PRs-tab row's `what` (toPrs): red CI or an unknown state stand out, a green CI reads as done.
export function whatTone(what: string, trouble: string[]): Tone | undefined {
  if (trouble.length || /CI red|closed/.test(what)) return 'error'
  if (/pending|unknown/.test(what)) return 'warning'
  if (/CI green|merged/.test(what)) return 'success'
  return undefined
}

// The fact at the right of a task's row: the stage and its time while it runs; once done, the first PR with trouble,
// else (under DONE) the first PR; else the state's word. A DONE task under NEEDS YOU whose PRs are fine is there for
// another reason (criteria, a follow-up), so its PR would hide it. A DONE row under DONE stays dim, as Ships leaves its
// finished rows.
export function factOf(t: PanelTask, now: number): Fact {
  const l = look(t)
  if (t.status === 'RUNNING' && t.section !== 'needs') {
    return { text: [t.stage, since(t.stageSince, now)].filter(Boolean).join(' · '), tone: undefined }
  }
  const pr = t.prs.find(p => p.trouble.length) ?? (t.section === 'done' ? t.prs[0] : undefined)
  if (t.status === 'DONE' && pr) {
    const f = prFact(pr)
    return { text: `PR #${pr.number} · ${f.text}`, tone: f.tone }
  }
  return { text: l.word, tone: t.section === 'done' && t.status === 'DONE' ? undefined : l.tone }
}

// The line under a row: why the task is where it is. Not for a finished one, nor where it only repeats the stage.
export function noteOf(t: PanelTask): string {
  if (t.section === 'done' || !t.reason || t.reason === t.stage) return ''
  return t.reason
}

function line(t: PanelTask): string {
  const bits = [`${label(t)} ${t.stage}/${t.status}: ${t.reason}`]
  if (t.title) bits.push(`"${t.title}"`)
  if (t.criteria) bits.push(`criteria ${t.criteria}`)
  if (t.prs.length) bits.push(t.prs.map(p => `PR #${p.number}${p.trouble.length ? ' (' + p.trouble.join(', ') + ')' : ''}`).join(' '))
  return bits.join(' · ')
}

// The read-only tool's answer: every task by section, or one task in detail.
export function describe(tasks: PanelTask[], meta: PanelMeta, id?: string): string {
  if (meta.isMissing) return 'TEMPO panel: tempo_dash.py was not found next to the tempo plugin, so no task can be read.'
  if (!meta.at) return `TEMPO panel: no read yet${meta.error ? ' (' + meta.error + ')' : ''}.`
  const age = meta.error ? ` The last read failed: ${meta.error}.` : ''
  if (id) {
    const found = findTasks(tasks, id)
    if (found.length > 1) return several(id, found) + age
    const t = found[0]
    if (!t) return `No listed TEMPO task ${id}. Listed: ${tasks.map(label).join(', ') || 'none'}.${age}`
    const out = [
      line(t),
      `Folder: ${t.dir}`,
      `Flow ${t.flow || '?'}, lane ${t.lane || '?'}, autopilot ${t.autopilot ? 'on' : 'off'}`,
    ]
    if (t.next) out.push(`Next: ${t.next}`)
    if (t.waiting) out.push(`Waiting on: ${t.waiting}` + (t.waitingText ? '\n' + t.waitingText : ''))
    if (t.unmet.length) out.push(`Criteria not met: ${t.unmet.join(', ')}`)
    if (t.issues.length) out.push(`Issues: ${t.issues.join('; ')}`)
    for (const p of t.prs) out.push(`PR ${p.url}${p.liveState ? ' ' + p.liveState : ''}${p.unverified ? ' (unverified)' : ''}`)
    const kids = childrenOf(tasks, t.tag)
    if (kids.length) out.push('Children: ' + kids.map(k => `${label(k)} ${k.stage}/${k.status}`).join(', '))
    const d = driver(t, tasks)
    const fill = `/tempo:resume ${d.task} [answer]` + (d === t ? '' : ` (its parent ${label(d)} runs it)`)
    out.push(isHere(d, meta.here) ? `Resume with ${fill}` : `To resume it, ${runIn(d, fill)}`)
    return out.join('\n') + age
  }
  const out: string[] = []
  for (const [key, title] of SECTIONS) {
    const top = topLevel(tasks, key)
    if (!top.length) continue
    out.push(title)
    for (const t of top) {
      out.push('- ' + line(t))
      for (const k of childrenOf(tasks, t.tag)) out.push('  - ' + line(k))
    }
  }
  return (out.length ? out.join('\n') : 'No TEMPO task running or changed in the last 24 hours.') + age
}

// Campaigns: the body of `tempo_dash.py campaigns --json` (or /api/campaigns), tempo_campaign.py's status_body. The engine
// judges every node and orders the needs; nothing here judges them again. A malformed campaign or node is skipped.
const num = (v: unknown): number => (typeof v === 'number' && isFinite(v) ? v : 0)
const numOrNull = (v: unknown): number | null => (typeof v === 'number' && isFinite(v) ? v : null)

function toNode(v: unknown): CampaignNode | null {
  const n = obj(v)
  if (!str(n.id)) return null
  return {
    id: str(n.id),
    key: str(n.key) || str(n.id),
    title: str(n.title),
    status: str(n.status),
    reason: str(n.reason),
    wave: num(n.wave),
    weight: num(n.weight),
    waitsOn: list(n.waits_on).map(obj).map(w => ({ id: str(w.id), kind: str(w.kind), met: w.met === true, why: str(w.why) })),
    prs: list(n.prs).map(obj).filter(p => str(p.url)).map(p => ({ url: str(p.url), number: prNumber(str(p.url)), state: str(p.state), ci: str(p.ci) })),
    question: str(n.question) || null,
    onCriticalPath: n.on_critical_path === true,
  }
}

function toNeed(v: unknown): CampaignNeed {
  const n = obj(v)
  return {
    node: str(n.node) || null,
    key: str(n.key) || null,
    kind: str(n.kind),
    text: str(n.text),
    question: str(n.question) || null,
    pr: str(n.pr) || null,
    actions: list(n.actions).map(obj).filter(a => str(a.label) && str(a.fill)).map(a => ({ label: str(a.label), fill: str(a.fill) })),
  }
}

function toLimit(v: unknown): CampaignLimit | null {
  const l = obj(v)
  if (!str(l.window) && !str(l.reason)) return null
  return { window: str(l.window), usedPct: numOrNull(l.used_pct), resetsAt: numOrNull(l.resets_at), reason: str(l.reason), source: str(l.source) }
}

function toWindow(v: unknown): CampaignWindow | null {
  const w = obj(v)
  if (numOrNull(w.used_pct) === null) return null
  return { usedPct: num(w.used_pct), resetsAt: numOrNull(w.resets_at), ageS: num(w.age_s), source: str(w.source) }
}

function toUsage(v: unknown): CampaignUsage {
  const u = obj(v)
  return { state: str(u.state) || 'none', ageS: numOrNull(u.age_s), oneAtATime: u.one_at_a_time === true, fiveHour: toWindow(u.five_hour), sevenDay: toWindow(u.seven_day) }
}

export function toCampaigns(body: unknown): Campaign[] {
  const out: Campaign[] = []
  for (const c of list(obj(body).campaigns).map(obj)) {
    if (!str(c.id)) continue
    const counts = obj(c.counts)
    const weight = obj(c.weight)
    out.push({
      id: str(c.id),
      title: str(c.title),
      repo: str(c.repo),
      state: str(c.state),
      reason: str(c.reason),
      hold: str(c.hold) || null,
      done: num(counts.done) + num(counts.skipped),
      total: num(counts.total),
      progress: num(c.progress),
      running: num(counts.running),
      eta: numOrNull(c.eta),
      etaLow: numOrNull(c.eta_low),
      etaHigh: numOrNull(c.eta_high),
      weightUsed: num(weight.used),
      weightMax: num(weight.max),
      usd: numOrNull(c.usd),
      planMd: str(c.plan_md),
      summary: str(c.summary) || null,
      waves: list(c.waves).map(w => list(w).map(toNode).filter((n): n is CampaignNode => n !== null)),
      needs: list(c.needs_you).map(toNeed).filter(n => n.text || n.actions.length),
      limit: toLimit(c.limit),
      usage: toUsage(c.usage),
    })
  }
  return out
}

// A time of day (HH:MM, the machine's own clock) of seconds since the epoch; '-' when there is none.
export function clockAt(at: number | null): string {
  if (at === null) return '-'
  const d = new Date(at * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

// A reset time as the engine writes it: HH:MM within the next 20 hours, else `Mon 21 Dec HH:MM`; '-' when there is none.
export function whenAt(at: number | null, now: number): string {
  if (at === null) return '-'
  if (at - now < 20 * 3600) return clockAt(at)
  const d = new Date(at * 1000)
  return `${DAYS[d.getDay()]} ${String(d.getDate()).padStart(2, '0')} ${MONTHS[d.getMonth()]} ${clockAt(at)}`
}

// How long until a time: `in 2d 3h`, `in 1h 12m`, `in 40m`, `now` once it passed.
export function untilText(at: number, now: number): string {
  const m = Math.ceil((at - now) / 60)
  if (m <= 0) return 'now'
  const d = Math.floor(m / 1440)
  const h = Math.floor((m % 1440) / 60)
  if (d) return `in ${d}d ${h}h`
  return h ? `in ${h}h ${m % 60}m` : `in ${m}m`
}

const WINDOW_WORD: Record<string, string> = { five_hour: '5h', seven_day: '7d' }

// The usage limit the campaign waits on: its window and percentage, when it resets and how long that is. A LIMIT
// campaign resumes by itself; a PAUSED or CAPPED one only shows the limit it would wait on. '' with no limit.
export function limitText(c: Pick<Campaign, 'state' | 'limit'>, now: number): string {
  const l = c.limit
  if (!l) return ''
  const what = l.window === 'account' || l.usedPct === null
    ? 'account usage limit'
    : `${WINDOW_WORD[l.window] ?? l.window} window ${Math.round(l.usedPct)}%`
  const reset = l.resetsAt === null ? 'reset unknown' : `resets ${whenAt(l.resetsAt, now)} (${untilText(l.resetsAt, now)})`
  return c.state === 'LIMIT' ? `${what} · ${reset} · resumes by itself` : `a usage limit holds too: ${what} · ${reset}`
}

// The last usage reading, as the workers' status line writes it: `usage 5h 42% @15:00 · 7d 59% @Mon 21 Dec 09:00`.
// A stale reading says the use is unknown, and one node at a time only while admission applies that rule (the
// supervisor's one_at_a_time); '' with no reading at all (an API-key account).
export function usageText(u: CampaignUsage, now: number): string {
  if (u.state === 'none') return ''
  const parts: string[] = []
  for (const [word, w] of [['5h', u.fiveHour], ['7d', u.sevenDay]] as const) {
    if (w) parts.push(`${word} ${Math.round(w.usedPct)}%${w.resetsAt === null ? '' : ` @${whenAt(w.resetsAt, now)}`}`)
  }
  if (!parts.length) return ''
  const age = u.ageS === null ? '' : ` · read ${Math.round(u.ageS / 60)} min ago`
  return `usage ${parts.join(' · ')}${age}${u.state !== 'stale' ? '' : u.oneAtATime ? ': unknown now, one node at a time' : ': unknown now'}`
}

// The campaign's one-line progress: `[#####-----] 5/12  ETA 16:40-18:10  w4/6`. Done counts skipped nodes, as progress does.
// The ETA is a range (one time from an engine of 0.54.0 or older, or when both ends are under 10 minutes apart). An ETA 20 hours or more ahead names its weekday and date (`Sun 20 Dec 14:55`); `-` is no estimate.
export function barText(c: Pick<Campaign, 'done' | 'total' | 'eta' | 'weightUsed' | 'weightMax'> & Partial<Pick<Campaign, 'etaLow' | 'etaHigh'>>, width = 10, now: number = Date.now() / 1000): string {
  const share = c.total ? Math.min(1, c.done / c.total) : 0
  const full = Math.round(share * width)
  const { etaLow: low, etaHigh: high } = c
  const eta = low == null || high == null || high - low < 600 ? whenAt(low ?? c.eta, now) : `${whenAt(low, now)}-${whenAt(high, now)}`
  return `[${'#'.repeat(full)}${'-'.repeat(width - full)}] ${c.done}/${c.total}  ETA ${eta}  w${c.weightUsed}/${c.weightMax}`
}

// The Campaign tab's label: done of total over every listed campaign, and how many needs wait on you.
export function campaignTab(camps: Campaign[]): string {
  const done = camps.reduce((a, c) => a + c.done, 0)
  const total = camps.reduce((a, c) => a + c.total, 0)
  const needs = camps.reduce((a, c) => a + c.needs.length, 0)
  return `Campaign ${done}/${total}${needs ? ` · ${needs} !` : ''}`
}

// A node's icon, word and color, as look() does for a task.
export function nodeLook(status: string): { icon: string; word: string; tone: Tone | undefined } {
  const word = (status || '?').toLowerCase()
  switch (status) {
    case 'DONE':
      return { icon: '✔', word, tone: 'success' }
    case 'STARTING':
    case 'QUEUED':
    case 'RUNNING':
    case 'CI-WAIT':
      return { icon: '●', word, tone: 'suggestion' }
    case 'WAITING':
      return { icon: '■', word, tone: 'warning' }
    case 'BLOCKED':
    case 'STALLED':
    case 'LIMIT':
    case 'PAUSED':
    case 'ORPHANED':
      return { icon: '◌', word, tone: 'warning' }
    case 'FAILED':
    case 'ABORTED':
    case 'BLOCKED-BY':
      return { icon: '✖', word, tone: 'error' }
    case 'SKIPPED':
      return { icon: '–', word, tone: undefined }
    default:
      return { icon: '○', word, tone: undefined }
  }
}

// A node in its wave's column: status word, key, and each PR as `#n ci`.
export function nodeText(n: CampaignNode): string {
  const prs = n.prs.map(p => `#${p.number}${p.state === 'MERGED' ? ' merged' : p.state === 'CLOSED' ? ' closed' : p.ci && p.ci !== '-' ? ' ' + p.ci : ''}`)
  return [nodeLook(n.status).word, n.key, ...prs].join(' ')
}

// The line under the bar: why the campaign is not simply running (a hold, a cap, a pause), else nothing.
export function campaignNote(c: Pick<Campaign, 'state' | 'reason' | 'hold'>): string {
  const bits = []
  if (c.state !== 'RUNNING') bits.push(c.state.toLowerCase() + (c.reason ? `: ${c.reason}` : ''))
  if (c.hold) bits.push(`new starts held: ${c.hold}`)
  return bits.join(' · ')
}

export function needKey(c: Pick<Campaign, 'id'>, n: Pick<CampaignNeed, 'node' | 'kind'>): string {
  return `${c.id}/${n.node ?? '-'}/${n.kind}`
}

// What the last read saw: each need, and each campaign's state (as `<id>#<STATE>`).
export function needsSeen(camps: Campaign[]): Set<string> {
  return new Set(camps.flatMap(c => [`${c.id}#${c.state}`, ...c.needs.map(n => needKey(c, n))]))
}

// One note when a campaign turns LIMIT or PAUSED, or RUNNING again after one of those, a cap or ORPHANED. ORPHANED
// and CAPPED get theirs from their need (campaign-orphaned, cap). None for a campaign the last read did not list.
function stateNote(prev: ReadonlySet<string>, c: Campaign): Note | null {
  const was = [...prev].find(k => k.startsWith(`${c.id}#`))?.slice(c.id.length + 1)
  if (!was || was === c.state) return null
  const why = c.reason ? `: ${c.reason}` : ''
  const key = `campaign-${c.id}#${c.state}`
  if (c.state === 'LIMIT') return { key, text: `campaign ${c.id} waits out a usage limit${why}; it resumes by itself` }
  if (c.state === 'PAUSED') return { key, text: `campaign ${c.id} paused${why}` }
  if (c.state === 'RUNNING' && ['LIMIT', 'PAUSED', 'CAPPED', 'ORPHANED'].includes(was)) return { key, text: `campaign ${c.id} running again${why}` }
  return null
}

// One note per need that appeared since the last read (by campaign, node and kind), and one per state change above;
// none on the first read.
export function campaignNotes(prev: ReadonlySet<string> | null, camps: Campaign[]): Note[] {
  if (!prev) return []
  const out: Note[] = []
  for (const c of camps) {
    const s = stateNote(prev, c)
    if (s) out.push(s)
    for (const n of c.needs) {
      const key = needKey(c, n)
      if (!prev.has(key)) out.push({ key: `campaign-${key}`, text: `campaign ${c.id}: ${n.text || n.kind}` })
    }
  }
  return out
}
