/** The step list drawn under one `harness run` or `harness wait` call. */
export type Card = {
  run: string
  revision?: number
  elapsed: string
  head: string
  lines: string[]
  status: string
  outcome?: string
  final: boolean
  models?: string
  task?: string
  plan?: string
  proof?: { text: string; tone: 'ok' | 'bad' | 'wait' }[]
  files?: { name: string; added: number; removed: number }[]
  mermaid?: string
  attempt?: string
  round?: number
  phase?: string
  updates?: string[]
  counts?: { source: number; tests: number }
  flow?: {
    kind: 'branch' | 'sequence' | 'state'
    input: string
    rule: string
    question?: string
    answer?: string
    changed?: string
    tradeoff?: string
    cases: [string, string][]
    before?: [string, string][]
    same: string
    refs: string[]
  }
  request?: string
  clarified?: string
  steps?: string[]
  change?: Record<string, string>
  result?: {
    status?: string
    rounds?: number
    added?: number
    removed?: number
    files?: number
    tokens?: number
    concurrent?: string[]
    findings?: string[]
    removals?: string[]
    restore?: string
    stop?: string
  }
}

/** References to the existing tool cards, scoped to this conversation. */
export type RunLink = {
  run: string
  card: string
  archive?: { file: string; title: string; label: string; elapsed: string; revision: number }
}
export type Browse = { pinned?: string; page?: number }

declare module 'claude-code' {
  interface PluginState {
    'myharness': {
      cards: StateFamily<Card>
      panel: Card | null
      tab: string
      runs: RunLink[]
      browse: Browse
    }
  }
}
