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
}

declare module 'claude-code' {
  interface PluginState {
    'myharness': { cards: StateFamily<Card>; panel: Card | null }
  }
}
