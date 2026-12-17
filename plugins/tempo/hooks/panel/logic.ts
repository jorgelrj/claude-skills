// Pure functions of the TEMPO panel: tempo_dash.py's JSON in, rows, texts and notifications out.
// tempo_dash.py decides each task's section (needs, running, done) and reason; nothing here judges a task again.

import type { PanelMeta, PanelPr, PanelPrRow, PanelPrs, PanelSection, PanelTask } from '../../types'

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
        if (look.mergeStateStatus === 'DIRTY') trouble.push('conflict')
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
    } else if (t.status !== was.status && ['DONE', 'FAILED', 'ABORTED'].includes(t.status)) {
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
