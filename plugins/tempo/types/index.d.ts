// The TEMPO panel's state: what tempo_dash.py printed, trimmed to what the pane draws.

export type PanelSection = 'needs' | 'running' | 'done'

export type PanelPr = {
  url: string
  number: string
  // GitHub's last look, when the dashboard or `tempo_dash.py prs` asked for one: 'CI red', 'conflict', ...
  trouble: string[]
  liveState: string | null
  unverified: boolean
}

export type PanelTask = {
  tag: string
  task: string
  dir: string
  // the checkout (or workspace root) holding the task's .tempo/<id>, as a real path once the panel resolved it
  repo: string
  checkout: string
  title: string
  stage: string
  status: string
  section: PanelSection
  reason: string
  flow: string
  lane: string
  autopilot: boolean
  next: string
  waiting: string
  waitingText: string
  criteria: string
  unmet: string[]
  issues: string[]
  prs: PanelPr[]
  parent: string | null
  stageSince: string
}

export type PanelMeta = {
  // seconds since the epoch of the last good read, 0 before the first
  at: number
  error: string
  // tempo_dash.py was not found next to this plugin
  isMissing: boolean
  source: 'cli' | 'dashboard' | ''
  // the session's repo: git's top of its folder (else the folder), as a real path; '' until read
  here: string
}

export type PanelPrRow = {
  url: string
  repo: string
  number: string
  task: string
  tag: string
  depth: number
  what: string
  trouble: string[]
  unverified: boolean
}

export type PanelPrs = { at: number; error: string; rows: PanelPrRow[]; answered: number; asked: number }

declare module 'claude-code' {
  interface PluginState {
    tempo: {
      tasks: Shaped<PanelTask[]>
      meta: Shaped<PanelMeta>
      selected: string | null
      view: 'tasks' | 'prs'
      prs: Shaped<PanelPrs>
    }
  }
}
