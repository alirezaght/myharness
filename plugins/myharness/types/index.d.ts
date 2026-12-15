/** The step list drawn under one `harness run` or `harness wait` call. */
export type Card = {
  head: string
  lines: string[]
  status: string
  final: boolean
  models?: string
  task?: string
  plan?: string
  diagram?: string[]
  graph?: {
    nodes: {
      id: string
      label: string
      path?: string
      layer: 'callers' | 'changed' | 'dependencies' | 'tests'
      owner?: boolean
      reused?: boolean
      added?: number
      removed?: number
      status?: string
    }[]
    edges: { from: string; to: string; kind: string }[]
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
