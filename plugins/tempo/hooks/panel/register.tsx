// The TEMPO panel: a pane beside the chat with the TEMPO tasks on this machine (NEEDS YOU, RUNNING, DONE), a status
// line count, notifications for changes seen while it watches, one line under each answer while something waits on the
// person (turn.complete), and a read-only `tasks` tool for the model.
//
// It reads only: `tempo_dash.py list --json --lite` and `tempo_dash.py campaigns --json` every 20 s (or the dashboard's
// /api/tasks and /api/campaigns when one runs), `tempo_dash.py prs --json` while its PRs view is on screen, and `tempo_dash.py waiting --json` every 120 s while a PR
// waits on the person (the two reads that ask GitHub, cached 120 s by the script). Its actions only fill the prompt box or copy a path; nothing runs until the person sends it. They fill it only
// for a task whose .tempo/ is in the session's folder (a workspace child: its parent's); else the pane says where to run it.
// It does nothing in a session no person sits at (`claude -p`, a fleet worker), and stays quiet when the tempo
// scripts are missing (it registers no tool then). /tempo:panel is commands/panel.md, answered here (see command.run).

import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, RenderChildren } from 'claude-code'

import type { Campaign, PanelMeta, PanelTask } from '../../types'
import {
  SECTIONS,
  barText,
  campaignNote,
  campaignNotes,
  campaignTab,
  limitText,
  needsSeen,
  nodeLook,
  nodeText,
  toCampaigns,
  usageText,
  canResume,
  childrenOf,
  describe,
  factOf,
  findTasks,
  fit,
  look,
  noteOf,
  prFact,
  since,
  whatTone,
  label,
  driver,
  followUpFill,
  isHere,
  hiddenText,
  notes,
  panelArgs,
  projectTasks,
  resumeFill,
  runIn,
  seenOf,
  several,
  statusText,
  toPrs,
  toTasks,
  toWaits,
  topLevel,
  waitLine,
} from './logic'
import type { Fact, Seen, Tone, Waits } from './logic'

const PANE = 'tempo'
const TITLE = 'TEMPO'
const TICK_MS = 20_000
const PRS_MS = 180_000
const FRESH_MS = 1_500
const WAITS_MS = 120_000

const tasksAtom = atom({ plugin: 'tempo', key: 'tasks' } as const, [], { shape: 'tasks-2' })
const metaAtom = atom(
  { plugin: 'tempo', key: 'meta' } as const,
  { at: 0, error: '', isMissing: false, source: '', here: '' },
  { shape: 'meta-2' },
)
const selectedAtom = atom({ plugin: 'tempo', key: 'selected' } as const, null)
const viewAtom = atom({ plugin: 'tempo', key: 'view' } as const, 'tasks')
// The Tasks view's project filter: this session's project ('here') or every project ('all'); kept until the session ends.
const scopeAtom = atom({ plugin: 'tempo', key: 'scope' } as const, 'here')
const prsAtom = atom(
  { plugin: 'tempo', key: 'prs' } as const,
  { at: 0, error: '', rows: [], asked: 0, answered: 0 },
  { shape: 'prs-1' },
)
const campaignsAtom = atom(
  { plugin: 'tempo', key: 'campaigns' } as const,
  { at: 0, error: '', list: [] },
  { shape: 'campaigns-2' },
)

type Shell = EngineInterface

// Module state: a reload starts it over, which only means the next read is a first read again (no notification).
const run = { isOn: false, isBusy: false, isPrsBusy: false, prsSeenAt: 0, waitsAt: 0, script: '' }
let prev: Record<string, Seen> | null = null
let prevNeeds: Set<string> | null = null
// What waits on the person, of the last good read; and the failed read that was already said under an answer.
let waits: Waits | null = null
let saidError = ''

async function python($: Shell, args: string[]) {
  for (const exe of ['python3', 'python']) {
    try {
      return await $.process.run([exe, run.script, ...args], { timeoutMs: 60_000 })
    } catch {
      // not on PATH: try the next name
    }
  }
  throw new Error('python3 is not on PATH')
}

async function cacheDir($: Shell): Promise<string> {
  return (await $.env.get('TEMPO_CACHE')) || `${await $.env.get('HOME')}/.cache/tempo`
}

// The folders of the listed tasks whose `owners` holds this Claude session's pid, so a stop it raises itself is not
// notified twice.
async function owned($: Shell, body: unknown): Promise<Set<string>> {
  try {
    const pid = Number((await $.process.hookEnv()).CLAUDE_PID)
    const rows = (body as { tasks?: { dir?: unknown; owners?: unknown }[] }).tasks ?? []
    const mine = rows.filter(t => Array.isArray(t.owners) && t.owners.includes(pid))
    return new Set(mine.map(t => String(t.dir).replace(/\/+$/, '')))
  } catch {
    return new Set()
  }
}

// A folder as a real path, so a link or a second spelling of one checkout compares equal; the path as given when it
// cannot be resolved.
const realPaths = new Map<string, string>()
async function real($: Shell, path: string): Promise<string> {
  const known = realPaths.get(path)
  if (known !== undefined) return known
  let out = path.replace(/\/+$/, '')
  try {
    const st = await $.fs.stat(path, { resolve: true })
    if (st.realPath) out = st.realPath.replace(/\/+$/, '')
  } catch {
    // missing or refused: keep the path as given
  }
  realPaths.set(path, out)
  return out
}

// The session's folder, as a real path: where /tempo:resume reads `.tempo/<id>`. Not git's top folder, since a task
// claimed in a subfolder lives there. Read at each refresh, since /cd or a worktree move changes it. '' when unknown,
// and then no action fills the prompt.
async function sessionFolder($: Shell): Promise<string> {
  try {
    const root = await $.session.root()
    return root ? await real($, root) : ''
  } catch {
    return ''
  }
}

// The version in this plugin's manifest, read at each use: a checkout changes it in place.
async function ownVersion($: Shell): Promise<string> {
  return String(JSON.parse(await $.fs.read(`${$.plugin.root}/.claude-plugin/plugin.json`)).version)
}

// The dashboard's /api/tasks (or /api/campaigns) when a server of this panel's own tempo_dash.py and version runs (one
// read for every session), else null: another install's or version's server may answer in another shape.
async function fromDashboard($: Shell, path = '/api/tasks'): Promise<unknown | null> {
  try {
    const rec = JSON.parse(await $.fs.read(`${await cacheDir($)}/dash.json`))
    const port = Number(rec.port)
    if (!port || typeof rec.script !== 'string' || (await real($, rec.script)) !== (await real($, run.script))) return null
    if (rec.version !== (await ownVersion($))) return null
    const r = await $.http.fetch(`http://127.0.0.1:${port}${path}`, { timeoutMs: 10_000 })
    return r.ok ? JSON.parse(r.text) : null
  } catch {
    return null
  }
}

function failure(r: { exitCode: number; stdout: string; stderr: string }): string {
  return (r.stderr || r.stdout).trim().split('\n').pop() || `exit ${r.exitCode}`
}

// The campaigns (tempo_campaign.py status_body, through tempo_dash.py): the engine reads only its registry, so this is
// cheap. A new need gives one notification; the first read is a baseline.
async function refreshCampaigns($: Shell, viaDashboard: boolean) {
  const now = Math.floor((await $.clock.now()) / 1000)
  try {
    let body = viaDashboard ? await fromDashboard($, '/api/campaigns') : null
    if (body === null) {
      const r = await python($, ['campaigns', '--json'])
      if (r.exitCode !== 0) throw new Error(failure(r))
      body = JSON.parse(r.stdout)
    }
    const list = toCampaigns(body)
    for (const c of list) if (c.repo) c.repo = await real($, c.repo)
    for (const n of campaignNotes(prevNeeds, list)) {
      void $.ui.notify(n.text, { title: TITLE, key: `tempo-${n.key}` }).catch(() => undefined)
    }
    prevNeeds = needsSeen(list)
    const said = (body as { error?: unknown } | null)?.error
    await update($, campaignsAtom, () => ({ at: now, error: typeof said === 'string' ? fit(said, 200) : '', list }))
  } catch (err) {
    const error = err instanceof Error ? err.message : String(err)
    await update($, campaignsAtom, c => ({ ...c, at: now, error: fit(error, 200) }))
  }
}

async function refresh($: Shell) {
  if (!run.isOn || run.isBusy) return
  run.isBusy = true
  let viaDashboard = false
  try {
    let body = await fromDashboard($)
    let source: PanelMeta['source'] = 'dashboard'
    viaDashboard = body !== null
    if (body === null) {
      const r = await python($, ['list', '--json', '--lite'])
      if (r.exitCode !== 0) throw new Error(failure(r))
      body = JSON.parse(r.stdout)
      source = 'cli'
    }
    const tasks = toTasks(body)
    for (const t of tasks) if (t.repo) t.repo = await real($, t.repo)
    const here = await sessionFolder($)
    const now = Math.floor((await $.clock.now()) / 1000)
    for (const n of notes(prev, tasks, await owned($, body))) {
      void $.ui.notify(n.text, { title: TITLE, key: `tempo-${n.key}` }).catch(() => undefined)
    }
    prev = seenOf(tasks)
    waits = toWaits(body)
    // A PR on the list may have merged since: `waiting` asks GitHub (cached 120 s) and the next read has its answer.
    if (waits?.hasPr && now * 1000 - run.waitsAt >= WAITS_MS) {
      run.waitsAt = now * 1000
      void python($, ['waiting', '--json']).catch(() => undefined)
    }
    await update($, tasksAtom, () => tasks)
    await update($, metaAtom, () => ({ at: now, error: '', isMissing: false, source, here }))
    $.ui.status(statusText(tasks))
  } catch (err) {
    const error = err instanceof Error ? err.message : String(err)
    await update($, metaAtom, m => ({ ...m, error: fit(error, 200) }))
  }
  try {
    await refreshCampaigns($, viaDashboard)
  } finally {
    run.isBusy = false
  }
}

// The PRs view asks GitHub through the script only while that list is on screen (drawn in the last minute; a task's
// detail opened from it does not count), every 3 minutes at most.
async function refreshPrs($: Shell, force = false) {
  if (!run.isOn || run.isPrsBusy) return
  const now = await $.clock.now()
  const last = await read($, prsAtom)
  if (!force && ((await read($, viewAtom)) !== 'prs' || now - run.prsSeenAt > 60_000 || now / 1000 - last.at < PRS_MS / 1000)) return
  run.isPrsBusy = true
  try {
    const r = await python($, ['prs', '--json'])
    if (r.exitCode !== 0) throw new Error(failure(r))
    const got = toPrs(JSON.parse(r.stdout), Math.floor(now / 1000))
    await update($, prsAtom, () => got)
  } catch (err) {
    const error = err instanceof Error ? err.message : String(err)
    await update($, prsAtom, p => ({ ...p, at: Math.floor(now / 1000), error: fit(error, 200) }))
  } finally {
    run.isPrsBusy = false
  }
}

// Fire and forget: a read that fails after the session (or a test) ended is dropped, never an unhandled rejection.
function poke($: Shell) {
  refresh($).catch(() => undefined)
}

function pokePrs($: Shell, force = false) {
  refreshPrs($, force).catch(() => undefined)
}

async function showPrs($: Shell) {
  await update($, viewAtom, () => 'prs')
  run.prsSeenAt = await $.clock.now()
  pokePrs($, (await read($, prsAtom)).at === 0)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    if (!e.isInteractive) return started // `claude -p`: no pane, no polling
    // hc and tmux fleet workers are interactive sessions no person sits at; the fleet sets TEMPO_FLEET in them
    if (await $.env.get('TEMPO_FLEET')) return started
    run.script = `${$.plugin.root}/skills/orchestrator/scripts/tempo_dash.py`
    try {
      await $.fs.stat(run.script)
    } catch {
      await update($, metaAtom, m => ({ ...m, isMissing: true }))
      return started // quietly: no status line and no tool; /tempo:panel then runs commands/panel.md, which says why
    }
    run.isOn = true
    await $.tool.register({
      name: 'tasks',
      description:
        'Lists the TEMPO tasks on this machine as the TEMPO panel sees them: under NEEDS YOU, RUNNING and DONE, each ' +
        'with its stage, status, the reason it is in that section, criteria met, and open PRs with what GitHub last said. ' +
        'With `task` (`<project>/<id>` as the list shows it, such as tempo/T-042, or a bare id when only one project has it), shows that task in detail: next step, what it waits on, unmet criteria, ' +
        'issues, PRs and children. Read only: to act on a task, use /tempo:resume.',
      inputSchema: {
        type: 'object',
        properties: { task: { type: 'string', description: 'A TEMPO task as the list names it, <project>/<id> (tempo/T-042); a bare id (T-042, AV-5696) works when only one project has it' } },
      },
      isReadOnly: true,
      searchHint: 'tempo tasks status waiting running done PR criteria',
    })
    poke($)
    $.clock.every(TICK_MS, () => {
      poke($)
      pokePrs($)
    })
    return started
  })

  // One line under each answer of the main conversation: what waits on the person, campaign questions included, so that a
  // question asked many messages ago stays on screen. It reads again first (an answer just given is then gone), for
  // FRESH_MS at most, else it says the last read. It is drawn only: the transcript and the model do not get it.
  on('turn.complete', async ($, e, next) => {
    const done = await next(e)
    if (!run.isOn || e.agentId || e.reason !== 'answer') return done
    await Promise.race([refresh($).catch(() => undefined), $.clock.sleep(FRESH_MS)])
    const error = (await read($, metaAtom)).error
    let line = waitLine(waits, (await $.clock.now()) / 1000)
    if (error) {
      if (error !== saidError) line = `what waits on you could not be read: ${error}`
      saidError = error
    } else saidError = ''
    if (!line) return done
    return { ...done, text: done.text && done.text !== e.answer ? `${done.text}\n${line}` : line }
  }).catch(($, e, next) => next(e))

  // /tempo:panel is commands/panel.md, so it is named like every other TEMPO command (a mod's own command cannot hold a
  // colon). Where the panel runs, this answers it without `next`: the pane opens and no prompt reaches the model. Where it
  // does not (`claude -p`, a fleet worker, the scripts missing), the command's markdown runs and says why.
  // The markdown cannot be started by the model (disable-model-invocation), so it only ever runs through this hook.
  on('command.run', { command: 'tempo:panel' }, async ($, e, next) => {
    if (!run.isOn) return next(e)
    const { all, id } = panelArgs(String(e.args ?? ''))
    if (all) await update($, scopeAtom, () => 'all')
    let note = ''
    if (id) {
      const found = findTasks(await read($, tasksAtom), id)
      if (found.length > 1) note = ' ' + several(id, found)
      else if (!found.length) note = ` No listed TEMPO task ${id}; showing the list.`
      await update($, selectedAtom, () => (found.length === 1 && found[0] ? found[0].tag : null))
    }
    await $.ui.open({ id: PANE, title: TITLE, focus: true })
    poke($)
    return { text: 'TEMPO panel opened.' + note }
  }).catch(($, e, next) =>
    next.called ? next(e) : { text: 'TEMPO panel: the pane could not open here. /tempo:dash shows the same tasks in the browser.' })

  on('tool.run', { tool: 'mcp__tempo__tasks' }, async ($, e) => {
    if (run.isOn && !(await read($, metaAtom)).at) await refresh($)
    const id = typeof (e as { task?: unknown }).task === 'string' ? String((e as { task?: unknown }).task) : undefined
    return { result: describe(await read($, tasksAtom), await read($, metaAtom), id) }
  }).catch(() => ({ result: 'TEMPO panel: the tasks could not be read; run /tempo:resume with no id to list them.' }))

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const ui = $.ui.resolve(e)
    const { Box, Text, Button, Link } = ui
    const [tasks, meta, selected, view, scope, prs, camps] = await Promise.all([
      read($, tasksAtom),
      read($, metaAtom),
      read($, selectedAtom),
      read($, viewAtom),
      read($, scopeAtom),
      read($, prsAtom),
      read($, campaignsAtom),
    ])
    const now = await $.clock.now()

    if (meta.isMissing) {
      return <Text dimColor>The tempo scripts were not found next to this plugin, so no task can be listed.</Text>
    }

    const toTop = () => $.ui.scroll({ in: PANE, to: 'start' }).catch(() => undefined)
    const open = async (tag: string | null) => {
      await update($, selectedAtom, () => tag)
      await toTop()
    }
    const fill = (text: string) => $.prompt.fill({ text, mode: 'replace' })
    const t = selected ? tasks.find(x => x.tag === selected) : undefined

    // One line: who and what at the left, cut where it must be; the fact at the right, always whole.
    const line = (head: RenderChildren, title: string, fact: Fact) => (
      <Box flexDirection="row" justifyContent="space-between">
        <Box flexGrow={1} flexShrink={1}>
          <Text wrap="truncate-end">
            {head}
            {title ? <Text dimColor> {title}</Text> : null}
          </Text>
        </Box>
        <Box flexShrink={0} marginLeft={2}>
          <Text color={fact.tone} dimColor={fact.tone === undefined}>
            {fact.text}
          </Text>
        </Box>
      </Box>
    )

    const taskItem = (x: PanelTask, depth: number) => {
      const l = look(x)
      const isDone = x.section === 'done'
      const note = noteOf(x)
      const pad = '  '.repeat(depth) + (depth ? '↳ ' : '')
      const pr = x.prs.find(p => p.trouble.length) ?? x.prs[0]
      const isStuck = x.section === 'needs' && depth === 0
      const canFollow = x.status === 'DONE' && x.prs.length > 0
      const d = driver(x, tasks)
      const isAway = !isHere(d, meta.here)
      const isFollowAway = !isHere(x, meta.here) // a follow-up stays on the task itself
      return (
        <Box key={`i${x.tag}`} flexDirection="column">
          <Button key={`t${x.tag}`} label={`${label(x)}, ${l.word}`} plain onPress={() => open(x.tag)}>
            <Box flexDirection="column">
              {line(
                <Text>
                  {pad}
                  <Text color={l.tone}>{l.icon}</Text> <Text weight={isDone ? undefined : 'bold'}>{label(x)}</Text>
                </Text>,
                x.title,
                factOf(x, now),
              )}
              {note ? (
                <Text dimColor wrap="truncate-end">
                  {pad}
                  {'  '}
                  {note}
                </Text>
              ) : null}
            </Box>
          </Button>
          {isStuck && (canResume(x) || pr) ? (
            <Box flexDirection="row" gap={1} paddingLeft={3}>
              {canResume(x) && !isAway ? (
                <Button key={`resume:${x.tag}`} onPress={() => fill(resumeFill(x, tasks))}>
                  Resume
                </Button>
              ) : null}
              {canFollow && !isFollowAway ? (
                <Button key={`follow:${x.tag}`} onPress={() => fill(followUpFill(x))}>
                  Follow-up
                </Button>
              ) : null}
              {(canResume(x) && isAway) || (canFollow && isFollowAway) ? (
                <Button key={`where:${x.tag}`} label={`Copy ${canResume(x) && isAway ? d.repo : x.repo}`} onPress={press => $.ui.copy({ text: canResume(x) && isAway ? d.repo : x.repo, surface: press.surface })}>
                  Copy its folder
                </Button>
              ) : null}
              {pr ? <Link href={pr.url} label="Open PR" /> : null}
            </Box>
          ) : null}
        </Box>
      )
    }

    const field = (name: string, value: string | RenderChildren, tone?: Tone) => (
      <Box flexDirection="row">
        <Box width={10} flexShrink={0}>
          <Text dimColor>{name}</Text>
        </Box>
        {typeof value === 'string' ? (
          <Text wrap="wrap" color={tone}>
            {value}
          </Text>
        ) : (
          value
        )}
      </Box>
    )

    if (t) {
      const kids = childrenOf(tasks, t.tag)
      const l = look(t)
      const canFollow = t.status === 'DONE' && t.prs.length > 0
      // Where there is something concrete to fix, the follow-up is the way on.
      const isFix = canFollow && (t.unmet.length > 0 || t.prs.some(p => p.trouble.length > 0))
      const age = since(t.stageSince, now)
      const d = driver(t, tasks)
      const isAway = !isHere(d, meta.here)
      const isFollowAway = !isHere(t, meta.here) // a follow-up stays on the task itself
      return (
        <Box flexDirection="column">
          <Box flexDirection="row" flexWrap="wrap" columnGap={1} marginBottom={1}>
            <Button key="back" hotkey="b" onPress={() => open(null)}>
              ← Back
            </Button>
            {canResume(t) && !isAway ? (
              <Button key="resume" hotkey="r" variant={isFix ? undefined : 'primary'} onPress={() => fill(resumeFill(t, tasks))}>
                Resume
              </Button>
            ) : null}
            {canFollow && !isFollowAway ? (
              <Button key="follow" hotkey="f" variant={isFix ? 'primary' : undefined} onPress={() => fill(followUpFill(t))}>
                Follow-up
              </Button>
            ) : null}
            <Button key="copy" hotkey="c" onPress={press => $.ui.copy({ text: t.waiting ? `${t.dir}/${t.waiting.split('/').pop()}` : t.dir, surface: press.surface })}>
              Copy path
            </Button>
            {(canResume(t) && isAway) || (canFollow && isFollowAway) ? (
              <Button key="copy-repo" hotkey="o" onPress={press => $.ui.copy({ text: canResume(t) && isAway ? d.repo : t.repo, surface: press.surface })}>
                Copy its folder
              </Button>
            ) : null}
          </Box>
          <Text wrap="wrap">
            <Text weight="bold">{label(t)}</Text> {t.title || 'No title'}
          </Text>
          <Text dimColor wrap="truncate-end">
            {[t.flow, t.lane && `lane ${t.lane}`, `autopilot ${t.autopilot ? 'on' : 'off'}`, t.stage && `${t.stage}${age ? ' for ' + age : ''}`].filter(Boolean).join(' · ')}
          </Text>
          <Box flexDirection="column" marginY={1}>
            {field('State', `${l.word}: ${t.reason}`, l.tone)}
            {t.criteria
              ? field('Criteria', `${t.criteria.replace('/', ' of ')} met${t.unmet.length ? ' · not met: ' + t.unmet.join(', ') : ''}`, t.unmet.length ? 'warning' : undefined)
              : null}
            {t.issues.map((i, n) => (
              <Box key={`issue${n}`}>{field(n ? '' : 'Issues', i, 'warning')}</Box>
            ))}
            {t.prs.map(p => {
              const f = prFact(p)
              return (
                <Box key={`pr${p.url}`} flexDirection="column">
                  {field('PR', <Link href={p.url} label={`#${p.number}`} />)}
                  {field('Status', f.text.replace(/\?$/, '') + (p.unverified ? ' (as last recorded; GitHub not asked)' : ''), f.tone)}
                </Box>
              )
            })}
            {t.waiting ? field('Waiting', t.waiting.split('/').pop() ?? t.waiting, 'warning') : null}
            {t.next ? field('Next', t.next) : null}
            {isAway && canResume(t) ? field('Resume', runIn(d, resumeFill(t, tasks)), isFix ? undefined : 'suggestion') : null}
            {isFollowAway && canFollow ? field('Follow-up', runIn(t, followUpFill(t)), isFix ? 'suggestion' : undefined) : null}
          </Box>
          <Box flexDirection="column" overflowY="scroll" paddingRight={3}>
            {t.waitingText ? (
              <Box flexDirection="column" marginBottom={1}>
                <Text dimColor weight="bold">
                  WAITING ON YOU
                </Text>
                <Text wrap="wrap">{t.waitingText}</Text>
              </Box>
            ) : null}
            {kids.length ? (
              <Box flexDirection="column" marginBottom={1}>
                <Text dimColor weight="bold">
                  {`CHILDREN · ${kids.length}`}
                </Text>
                {kids.map(k => taskItem(k, 0))}
              </Box>
            ) : null}
            <Text dimColor weight="bold">
              DETAILS
            </Text>
            {field('Folder', t.dir)}
            {isAway && canResume(t) ? field('Run in', `${d.repo} (not this session's folder)`) : null}
            {t.checkout ? field('Project', t.checkout) : null}
          </Box>
        </Box>
      )
    }

    // The Tasks view lists the session's project only (the detail view, the tool and the campaigns keep every task).
    const { shown: listed, hidden, hiddenNeeds } = projectTasks(tasks, meta.here, scope)
    const hiddenLine = hiddenText(hidden, hiddenNeeds)
    const needs = topLevel(listed, 'needs').length
    // The Campaign tab shows only while the last read had a campaign; once none is left, its view falls back to the tasks.
    const isCampaign = view === 'campaign' && camps.list.length > 0
    const shown = listed.length // every row the list draws, children included, as Ships counts every ship
    const troubled = prs.rows.filter(r => r.trouble.length > 0 || whatTone(r.what, r.trouble) === 'error').length
    const tabs = (
      <Box flexDirection="column">
        <Box flexDirection="row" justifyContent="space-between" marginBottom={1}>
          <Box flexDirection="row" gap={1}>
            <Button key="tab-tasks" hotkey="t" variant={view === 'tasks' ? 'primary' : undefined} dimColor={view !== 'tasks'} onPress={() => update($, viewAtom, () => 'tasks')}>
              {`Tasks ${shown}${needs ? ` · ${needs} !` : ''}`}
            </Button>
            <Button key="tab-prs" hotkey="p" variant={view === 'prs' ? 'primary' : undefined} dimColor={view !== 'prs'} onPress={() => showPrs($)}>
              {`PRs${prs.at ? ' ' + prs.rows.length : ''}${troubled ? ` · ${troubled} !` : ''}`}
            </Button>
            {camps.list.length ? (
              <Button key="tab-campaign" hotkey="c" variant={isCampaign ? 'primary' : undefined} dimColor={!isCampaign} onPress={() => update($, viewAtom, () => 'campaign')}>
                {campaignTab(camps.list)}
              </Button>
            ) : null}
          </Box>
          <Box flexDirection="row" gap={1}>
            {meta.here && view === 'tasks' ? (
              <Button key="scope" hotkey="a" dimColor onPress={() => update($, scopeAtom, s => (s === 'here' ? 'all' : 'here'))}>
                {scope === 'here' ? 'All projects' : 'This project'}
              </Button>
            ) : null}
            {run.isBusy || (view === 'prs' && run.isPrsBusy) ? (
              <Text dimColor>reading…</Text>
            ) : (
              <Button key="refresh" hotkey="u" dimColor onPress={() => (view === 'prs' ? pokePrs($, true) : poke($))}>
                Refresh
              </Button>
            )}
          </Box>
        </Box>
        {meta.error ? (
          <Text color="warning" wrap="truncate-end">
            {`Read failed: ${meta.error}`}
          </Text>
        ) : null}
      </Box>
    )

    if (view === 'prs') {
      run.prsSeenAt = now // the PRs list refreshes only while it is drawn
      // The repos with something to fix come first.
      const repos = [...new Set(prs.rows.map(r => r.repo))]
        .map(repo => ({ repo, rows: prs.rows.filter(r => r.repo === repo) }))
        .sort((a, b) => Number(b.rows.some(r => whatTone(r.what, r.trouble) === 'error')) - Number(a.rows.some(r => whatTone(r.what, r.trouble) === 'error')))
      return (
        <Box flexDirection="column">
          {tabs}
          {prs.error ? (
            <Text color="warning" wrap="truncate-end">
              {`GitHub not asked: ${prs.error}`}
            </Text>
          ) : null}
          <Box flexDirection="column" overflowY="scroll" paddingRight={3}>
            {!prs.at ? <Text dimColor>Asking GitHub…</Text> : null}
            {prs.at && !prs.rows.length ? <Text dimColor>No open PR.</Text> : null}
            {repos.map(({ repo, rows }) => (
              <Box key={`repo-${repo}`} flexDirection="column" marginBottom={1}>
                <Text dimColor>{repo || '?'}</Text>
                {rows.map(r => (
                  <Button key={`pr-${r.url}`} label={`PR #${r.number}, ${r.task}`} plain onPress={() => open(r.tag)}>
                    {line(
                      <Text>
                        {'  '.repeat(r.depth)}
                        {r.depth ? '↳ ' : ''}#{r.number} <Text weight="bold">{r.task}</Text>
                      </Text>,
                      '',
                      { text: `${r.what}${r.trouble.length ? ' · ' + r.trouble.join(', ') : ''}${r.unverified ? ' · unverified' : ''}`, tone: whatTone(r.what, r.trouble) },
                    )}
                  </Button>
                ))}
              </Box>
            ))}
            {prs.at ? <Text dimColor>{`${prs.answered} of ${prs.asked} answered by GitHub`}</Text> : null}
          </Box>
        </Box>
      )
    }

    // A campaign: its bar, why it holds, NEEDS YOU with one button per action (filled only where the campaign's repo is
    // this session's folder, as for a task), then its waves as columns, a node per line.
    const campaignItem = (c: Campaign) => {
      const l = nodeLook(c.state === 'DONE' ? 'DONE' : c.state === 'RUNNING' ? 'RUNNING' : ['PARTIAL', 'STOPPED'].includes(c.state) ? 'FAILED' : 'WAITING')
      const note = campaignNote(c)
      const limit = limitText(c, camps.at)
      const usage = usageText(c.usage, camps.at)
      const isAway = !isHere(c, meta.here)
      return (
        <Box key={`camp-${c.id}`} flexDirection="column" marginBottom={1}>
          {line(
            <Text>
              <Text color={l.tone}>{l.icon}</Text> <Text weight="bold">{c.title || c.id}</Text>
            </Text>,
            c.title ? c.id : '',
            { text: c.state.toLowerCase(), tone: l.tone },
          )}
          <Text key={`bar-${c.id}`}>{barText(c, 10, camps.at)}</Text>
          {note ? (
            <Text color="warning" wrap="wrap">
              {note}
            </Text>
          ) : null}
          {limit ? (
            <Text key={`limit-${c.id}`} color={c.state === 'LIMIT' ? 'warning' : undefined} dimColor={c.state !== 'LIMIT'} wrap="wrap">
              {limit}
            </Text>
          ) : null}
          {usage ? (
            <Text key={`usage-${c.id}`} dimColor={c.usage.state !== 'stale'} color={c.usage.state === 'stale' ? 'warning' : undefined} wrap="wrap">
              {usage}
            </Text>
          ) : null}
          {c.needs.length ? (
            <Box flexDirection="column" marginTop={1}>
              <Text weight="bold" color="warning">
                {`NEEDS YOU · ${c.needs.length}`}
              </Text>
              {c.needs.map((n, i) => (
                <Box key={`need-${c.id}-${i}`} flexDirection="column">
                  <Text wrap="wrap">
                    <Text color="warning">■</Text> {n.text || n.kind}
                  </Text>
                  {isAway ? (
                    n.actions.map((a, j) => (
                      <Text key={`away-${c.id}-${i}-${j}`} dimColor wrap="wrap">
                        {'  '}
                        {runIn(c, a.fill)}
                      </Text>
                    ))
                  ) : (
                    <Box flexDirection="row" gap={1} paddingLeft={2}>
                      {n.actions.map((a, j) => (
                        <Button key={`act:${c.id}:${i}:${j}`} onPress={() => fill(a.fill)}>
                          {a.label}
                        </Button>
                      ))}
                      {n.pr ? <Link href={n.pr} label="Open PR" /> : null}
                    </Box>
                  )}
                </Box>
              ))}
              {isAway ? (
                <Box paddingLeft={2}>
                  <Button key={`camp-where:${c.id}`} label={`Copy ${c.repo}`} onPress={press => $.ui.copy({ text: c.repo, surface: press.surface })}>
                    Copy its folder
                  </Button>
                </Box>
              ) : null}
            </Box>
          ) : null}
          <Box flexDirection="row" gap={2} marginTop={1}>
            {c.waves.map((w, i) => (
              <Box key={`wave-${c.id}-${i}`} flexDirection="column" flexShrink={1}>
                <Text dimColor weight="bold" wrap="truncate-end">{`wave ${i}`}</Text>
                {w.map(n => {
                  const nl = nodeLook(n.status)
                  return (
                    <Text key={`node-${c.id}-${n.id}`} wrap="truncate-end" color={nl.tone} dimColor={nl.tone === undefined}>
                      {`${nl.icon} ${nodeText(n)}`}
                    </Text>
                  )
                })}
              </Box>
            ))}
          </Box>
        </Box>
      )
    }

    if (isCampaign) {
      return (
        <Box flexDirection="column">
          {tabs}
          <Box flexDirection="column" overflowY="scroll" paddingRight={3}>
            {camps.list.map(c => campaignItem(c))}
          </Box>
        </Box>
      )
    }

    const sections = SECTIONS.map(([key, title]) => {
      const top = topLevel(listed, key)
      if (!top.length) return null
      return (
        <Box key={`s-${key}`} flexDirection="column" marginBottom={key === 'done' ? 0 : 1}>
          <Text weight="bold" dimColor={key !== 'needs'} color={key === 'needs' ? 'warning' : undefined}>
            {`${title} · ${top.length}`}
          </Text>
          <Box flexDirection="column" rowGap={key === 'done' ? 0 : 1}>
            {top.map(x => (
              <Box key={`g${x.tag}`} flexDirection="column">
                {taskItem(x, 0)}
                {childrenOf(listed, x.tag).map(k => taskItem(k, 1))}
              </Box>
            ))}
          </Box>
        </Box>
      )
    }).filter(Boolean)

    return (
      <Box flexDirection="column">
        {tabs}
        {hiddenLine ? <Text dimColor>{hiddenLine}</Text> : null}
        <Box flexDirection="column" overflowY="scroll" paddingRight={3}>
          {!meta.at && !meta.error ? <Text dimColor>Reading the TEMPO tasks…</Text> : null}
          {meta.at && !sections.length ? (
            <Text dimColor>{hidden ? 'No TEMPO task in this project in the last 24 hours.' : 'No TEMPO task running or changed in the last 24 hours.'}</Text>
          ) : null}
          {sections}
        </Box>
      </Box>
    )
  })
}
