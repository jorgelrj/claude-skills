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
  // the folder holding the task's .tempo/<id>, as a real path once the panel resolved it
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
  // the session's folder, where /tempo:resume reads .tempo/<id>, as a real path; '' until read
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

// A campaign as `tempo_dash.py campaigns --json` (tempo_campaign.py status_body) gives it, trimmed to what the tab draws.
export type CampaignAction = { label: string; fill: string }

export type CampaignNeed = {
  // null for a need of the whole campaign (cap, campaign-orphaned)
  node: string | null
  key: string | null
  kind: string
  text: string
  question: string | null
  pr: string | null
  actions: CampaignAction[]
}

export type CampaignPr = { url: string; number: string; state: string; ci: string }

export type CampaignNode = {
  id: string
  key: string
  title: string
  status: string
  reason: string
  wave: number
  weight: number
  waitsOn: { id: string; kind: string; met: boolean; why: string }[]
  prs: CampaignPr[]
  question: string | null
  onCriticalPath: boolean
}

// The usage limit a campaign waits out (state LIMIT), or the one a PAUSED or CAPPED campaign would wait on.
export type CampaignLimit = {
  // five_hour, seven_day, or account (a fleet worker waits out the account's limit, or fleet gave up on one)
  window: string
  // null for an account limit
  usedPct: number | null
  // seconds since the epoch, null when the engine gave none
  resetsAt: number | null
  reason: string
  // usage, fleet or gave-up
  source: string
}

export type CampaignWindow = { usedPct: number; resetsAt: number | null; ageS: number; source: string }

// The supervisor's last usage reading: fresh, stale (unknown now) or none (no reading at all). oneAtATime: admission
// starts one node at a time now for want of a fresh reading (off with the usage rules off, or once stale too long).
export type CampaignUsage = {
  state: string
  ageS: number | null
  oneAtATime: boolean
  fiveHour: CampaignWindow | null
  sevenDay: CampaignWindow | null
}

export type Campaign = {
  id: string
  title: string
  // the checkout or workspace root it runs in, as a real path once the panel resolved it
  repo: string
  state: string
  reason: string
  hold: string | null
  // done and skipped nodes, as progress counts them
  done: number
  total: number
  progress: number
  running: number
  // seconds since the epoch, null when the engine gave none
  eta: number | null
  etaLow: number | null
  etaHigh: number | null
  weightUsed: number
  weightMax: number
  usd: number | null
  planMd: string
  summary: string | null
  waves: CampaignNode[][]
  needs: CampaignNeed[]
  limit: CampaignLimit | null
  usage: CampaignUsage
}

export type PanelCampaigns = { at: number; error: string; list: Campaign[] }

declare module 'claude-code' {
  interface PluginState {
    tempo: {
      tasks: Shaped<PanelTask[]>
      meta: Shaped<PanelMeta>
      selected: string | null
      view: 'tasks' | 'prs' | 'campaign'
      scope: 'here' | 'all'
      prs: Shaped<PanelPrs>
      campaigns: Shaped<PanelCampaigns>
    }
  }
}
