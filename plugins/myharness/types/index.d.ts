/** The step list drawn under one `harness run` or `harness wait` call. */
export type Card = {
  head: string
  lines: string[]
  status: string
  final: boolean
  models?: string
  task?: string
  plan?: string
  proof?: { text: string; tone: 'ok' | 'bad' | 'wait' }[]
  files?: { name: string; added: number; removed: number }[]
  tests?: 'pass' | 'fail' | 'unknown'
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
    findings?: string[]
    removals?: string[]
    restore?: string
    stop?: string
  }
}

declare module 'claude-code' {
  interface PluginState {
    'myharness': { cards: StateFamily<Card>; panel: Card | null; tab: string }
  }
}
