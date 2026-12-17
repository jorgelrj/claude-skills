// The TEMPO panel: a pane beside the chat with the TEMPO tasks on this machine (NEEDS YOU, RUNNING, DONE), a status
// line count, notifications for changes seen while it watches, and a read-only `tasks` tool for the model.
//
// It reads only: `tempo_dash.py list --json --lite` every 20 s (or the dashboard's /api/tasks when one runs), and
// `tempo_dash.py prs --json` while its PRs view is on screen (the one read that asks GitHub, cached 120 s by the
// script). Its actions only fill the prompt box or copy a path; nothing runs until the person sends it.
// It does nothing in a session no person sits at (`claude -p`, a fleet worker), and stays quiet when the tempo
// scripts are missing (it registers no tool then). /tempo:panel is commands/panel.md, answered here (see command.run).

import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { PanelMeta, PanelTask } from '../../types'
import {
  SECTIONS,
  canResume,
  childrenOf,
  describe,
  findTasks,
  fit,
  label,
  followUpFill,
  notes,
  resumeFill,
  seenOf,
  several,
  statusText,
  toPrs,
  toTasks,
  topLevel,
} from './logic'
import type { Seen } from './logic'

const PANE = 'tempo'
const TITLE = 'TEMPO'
const TICK_MS = 20_000
const PRS_MS = 180_000

const tasksAtom = atom({ plugin: 'tempo', key: 'tasks' } as const, [], { shape: 'tasks-1' })
const metaAtom = atom(
  { plugin: 'tempo', key: 'meta' } as const,
  { at: 0, error: '', isMissing: false, source: '' },
  { shape: 'meta-1' },
)
const selectedAtom = atom({ plugin: 'tempo', key: 'selected' } as const, null)
const viewAtom = atom({ plugin: 'tempo', key: 'view' } as const, 'tasks')
const prsAtom = atom(
  { plugin: 'tempo', key: 'prs' } as const,
  { at: 0, error: '', rows: [], asked: 0, answered: 0 },
  { shape: 'prs-1' },
)

type Shell = EngineInterface

// Module state: a reload starts it over, which only means the next read is a first read again (no notification).
const run = { isOn: false, isBusy: false, isPrsBusy: false, prsSeenAt: 0, script: '' }
let prev: Record<string, Seen> | null = null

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

// The task folders this Claude session runs (tempo_procs.py's sessions registry), so a stop it raises itself is not
// notified twice.
async function owned($: Shell): Promise<Set<string>> {
  try {
    const env = await $.process.hookEnv()
    const dirs = JSON.parse(await $.fs.read(`${await cacheDir($)}/sessions/${env.CLAUDE_PID}.json`))
    return new Set((Array.isArray(dirs) ? dirs : []).map(d => String(d).replace(/\/+$/, '')))
  } catch {
    return new Set()
  }
}

// The dashboard's /api/tasks when its server runs (one read for every session), else null.
async function fromDashboard($: Shell): Promise<unknown | null> {
  try {
    const port = Number(JSON.parse(await $.fs.read(`${await cacheDir($)}/dash.json`)).port)
    if (!port) return null
    const r = await $.http.fetch(`http://127.0.0.1:${port}/api/tasks`, { timeoutMs: 10_000 })
    return r.ok ? JSON.parse(r.text) : null
  } catch {
    return null
  }
}

function failure(r: { exitCode: number; stdout: string; stderr: string }): string {
  return (r.stderr || r.stdout).trim().split('\n').pop() || `exit ${r.exitCode}`
}

async function refresh($: Shell) {
  if (!run.isOn || run.isBusy) return
  run.isBusy = true
  try {
    let body = await fromDashboard($)
    let source: PanelMeta['source'] = 'dashboard'
    if (body === null) {
      const r = await python($, ['list', '--json', '--lite'])
      if (r.exitCode !== 0) throw new Error(failure(r))
      body = JSON.parse(r.stdout)
      source = 'cli'
    }
    const tasks = toTasks(body)
    const now = Math.floor((await $.clock.now()) / 1000)
    for (const n of notes(prev, tasks, await owned($))) {
      void $.ui.notify(n.text, { title: TITLE, key: `tempo-${n.key}` }).catch(() => undefined)
    }
    prev = seenOf(tasks)
    await update($, tasksAtom, () => tasks)
    await update($, metaAtom, () => ({ at: now, error: '', isMissing: false, source }))
    $.ui.status(statusText(tasks))
  } catch (err) {
    const error = err instanceof Error ? err.message : String(err)
    await update($, metaAtom, m => ({ ...m, error: fit(error, 200) }))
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

  // /tempo:panel is commands/panel.md, so it is named like every other TEMPO command (a mod's own command cannot hold a
  // colon). Where the panel runs, this answers it without `next`: the pane opens and no prompt reaches the model. Where it
  // does not (`claude -p`, a fleet worker, the scripts missing), the command's markdown runs and says why.
  // The markdown cannot be started by the model (disable-model-invocation), so it only ever runs through this hook.
  on('command.run', { command: 'tempo:panel' }, async ($, e, next) => {
    if (!run.isOn) return next(e)
    const id = String(e.args ?? '').trim()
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
    const { Box, Text, Button } = $.ui.resolve(e)
    const width = Math.max(20, e.props.bodyColumns)
    const [tasks, meta, selected, view, prs] = await Promise.all([
      read($, tasksAtom),
      read($, metaAtom),
      read($, selectedAtom),
      read($, viewAtom),
      read($, prsAtom),
    ])

    if (meta.isMissing) {
      return <Text dimColor>The tempo scripts were not found next to this plugin, so no task can be listed.</Text>
    }

    const open = (tag: string | null) => update($, selectedAtom, () => tag)
    const fill = (text: string) => $.prompt.fill({ text, mode: 'replace' })
    const t = selected ? tasks.find(x => x.tag === selected) : undefined

    if (t) {
      const kids = childrenOf(tasks, t.tag)
      const rows: string[] = [
        `${t.stage}/${t.status} · ${t.reason}`,
        `${t.flow || '?'} · lane ${t.lane || '?'} · autopilot ${t.autopilot ? 'on' : 'off'} · ${t.checkout}`,
      ]
      if (t.next) rows.push(`Next: ${t.next}`)
      if (t.criteria) rows.push(`Criteria met ${t.criteria}` + (t.unmet.length ? `; not met: ${t.unmet.join(', ')}` : ''))
      for (const i of t.issues) rows.push(`Issue: ${i}`)
      for (const p of t.prs) {
        rows.push(`PR #${p.number}${p.liveState ? ' ' + p.liveState.toLowerCase() : ''}${p.trouble.length ? ': ' + p.trouble.join(', ') : ''}${p.unverified ? ' (unverified)' : ''}`)
      }
      return (
        <Box flexDirection="column">
          <Text bold>{fit(`${label(t)} ${t.title}`, width)}</Text>
          <Box flexDirection="row">
            <Button key="back" hotkey="b" onPress={() => open(null)}>Back</Button>
            {canResume(t) && <Button key="resume" hotkey="r" onPress={() => fill(resumeFill(t))}>Resume</Button>}
            {t.status === 'DONE' && t.prs.length > 0 && (
              <Button key="follow" hotkey="f" onPress={() => fill(followUpFill(t))}>Follow-up</Button>
            )}
            <Button key="copy" hotkey="c" onPress={press => $.ui.copy({ text: t.waiting ? `${t.dir}/${t.waiting.split('/').pop()}` : t.dir, surface: press.surface })}>
              Copy path
            </Button>
          </Box>
          <Box flexDirection="column" overflowY="scroll">
            {rows.map((r, n) => <Text key={`r${n}`}>{fit(r, width * 3)}</Text>)}
            {t.waitingText ? <Text dimColor>{t.waitingText}</Text> : null}
            {kids.map(k => (
              <Button key={`k${k.tag}`} plain onPress={() => open(k.tag)}>
                {fit(`↳ ${label(k)} ${k.stage}/${k.status} ${k.reason}`, width)}
              </Button>
            ))}
          </Box>
        </Box>
      )
    }

    const tabs = (
      <Box flexDirection="row">
        <Button key="tab-tasks" hotkey="t" {...(view !== 'tasks' ? { plain: true as const } : {})} onPress={() => update($, viewAtom, () => 'tasks')}>Tasks</Button>
        <Button key="tab-prs" hotkey="p" {...(view !== 'prs' ? { plain: true as const } : {})} onPress={() => showPrs($)}>
          Open PRs
        </Button>
        <Text dimColor>{meta.error ? ` read failed: ${fit(meta.error, 40)}` : meta.at ? '' : ' reading…'}</Text>
      </Box>
    )

    if (view === 'prs') {
      run.prsSeenAt = await $.clock.now() // the PRs list refreshes only while it is drawn
      const repos = [...new Set(prs.rows.map(r => r.repo))]
      return (
        <Box flexDirection="column">
          {tabs}
          <Text dimColor>{prs.at ? `${prs.answered}/${prs.asked} answered by GitHub${prs.error ? ' · ' + fit(prs.error, 40) : ''}` : 'asking GitHub…'}</Text>
          <Box flexDirection="column" overflowY="scroll">
            {prs.at && !prs.rows.length ? <Text dimColor>No open PR.</Text> : null}
            {repos.map(repo => (
              <Box key={`repo-${repo}`} flexDirection="column">
                <Text dimColor>{repo || '?'}</Text>
                {prs.rows.filter(r => r.repo === repo).map(r => (
                  <Button key={`pr-${r.url}`} plain onPress={() => open(r.tag)}>
                    {fit(`${'  '.repeat(r.depth)}${r.depth ? '↳ ' : ''}#${r.number} ${r.task} ${r.what}${r.trouble.length ? ' · ' + r.trouble.join(', ') : ''}${r.unverified ? ' · unverified' : ''}`, width)}
                  </Button>
                ))}
              </Box>
            ))}
          </Box>
        </Box>
      )
    }

    const row = (x: PanelTask, depth: number) => (
      <Button key={`t${x.tag}`} plain onPress={() => open(x.tag)}>
        {fit(`${'  '.repeat(depth)}${depth ? '↳ ' : ''}${label(x)} ${x.stage} · ${x.reason}`, width)}
      </Button>
    )
    const sections = SECTIONS.map(([key, title]) => {
      const top = topLevel(tasks, key)
      if (!top.length) return null
      return (
        <Box key={`s-${key}`} flexDirection="column">
          <Text bold>{`${title} ${top.length}`}</Text>
          {top.flatMap(x => [row(x, 0), ...childrenOf(tasks, x.tag).map(k => row(k, 1))])}
        </Box>
      )
    }).filter(Boolean)

    return (
      <Box flexDirection="column">
        {tabs}
        <Box flexDirection="column" overflowY="scroll">
          {meta.at && !sections.length ? <Text dimColor>No TEMPO task running or changed in the last 24 hours.</Text> : null}
          {sections}
        </Box>
      </Box>
    )
  })
}

