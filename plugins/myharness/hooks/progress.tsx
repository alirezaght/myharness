import type { Register } from 'claude-code'

import { matchesCapture, matchesRun, readChange, readSolution } from '../solution.mjs'
import type { Browse, Card, RunLink } from '../types'

// Harness's live step list (#318): a pane beside the chat that opens by itself when a `/harness`
// request is sent or a `harness run` starts, a card under the Bash row of the run, and the status
// line. It reads the step list the run writes (`progress.view.json`), found through the note
// `harness run` and `wait` leave in Harness's state folder; it costs no model tokens. The pane
// keeps following the run after its command ends or moves to the background, until the result.

// Match only the command word. Claude often binds the path once, then amends
// the task via a heredoc before running "$H". Never expand or execute shell input.
const TASK = /^t\d{8}-\d{6}-[0-9a-f]{6}$/
function harnessCommand(command: string) {
  if (!command.includes('harness')) return
  const launchers = new Set<string>()
  const taskVars = new Map<string, string>()
  const isLauncher = (word: string) => /(?:^|\/)harness$/.test(word)
  const unquote = (word: string) => word.replace(/^(['"])(.*)\1$/, '$2')
  let delimiter = ''
  for (const line of command.replace(/\\\r?\n/g, '').split('\n')) {
    if (delimiter) {
      if (line.trimEnd().replace(/^\t+/, '') === delimiter) delimiter = ''
      continue
    }
    const words = line.match(/(?:[^\s;&|()"'\\]|\\.|"(?:[^"\\]|\\.)*"|'[^']*')+|[;&|()]/g) ?? []
    let head = true
    for (let i = 0; i < words.length; i++) {
      const word = words[i]!
      if (word.startsWith('#')) break
      if (/^[;&|()]$/.test(word)) {
        head = true
        continue
      }
      if (word.startsWith('<<') && !word.startsWith('<<<')) {
        delimiter = unquote(word.replace(/^<<-?/, '') || words[++i] || '')
        continue
      }
      if (!head) continue
      const binding = /^([a-zA-Z_]\w*)=(.*)$/.exec(word)
      if (binding) {
        const name = binding[1]!
        const literal = unquote(binding[2]!)
        if (TASK.test(literal)) taskVars.set(name, literal)
        else taskVars.delete(name)
        if (isLauncher(unquote(binding[2]!))) launchers.add(name)
        else launchers.delete(name)
        continue
      }
      head = false
      const executable = unquote(word)
      const variable = !word.startsWith("'") && /^\$(?:([a-zA-Z_]\w*)|\{([a-zA-Z_]\w*)\})$/.exec(executable)
      if (!isLauncher(executable) && !(variable && launchers.has(variable[1] || variable[2]!))) {
        continue
      }
      const verb = words[i + 1]
      if (verb !== 'run' && verb !== 'wait') continue
      for (const arg of words.slice(i + 2)) {
        if (/^[;&|()#]|^<</.test(arg)) break
        const task = unquote(arg)
        if (TASK.test(task)) return { verb, task }
        const ref = !arg.startsWith("'") && /^\$(?:([a-zA-Z_]\w*)|\{([a-zA-Z_]\w*)\})$/.exec(task)
        if (ref && taskVars.has(ref[1] || ref[2]!)) return { verb, task: taskVars.get(ref[1] || ref[2]!) }
      }
      return { verb, task: undefined }
    }
  }
}

const ENTRY = /^\s*[/$](?:myharness:)?harness(?:\s|$)/ // a `/harness <request>` prompt
const PANE = 'harness'
const POLL_MS = 1000
const RESULT_WAIT_MS = 15000
const STALE_MS = 5000 // a note or result older than the call is an earlier run's
const FOLLOW_MS = 3 * 60 * 60 * 1000 // the longest a run is followed
const IDLE_MS = 2 * 60 * 1000 // how long after its command a run with no step list is waited for
const panel = { plugin: 'myharness', key: 'panel' } as const
const tab = { plugin: 'myharness', key: 'tab' } as const
const runs = { plugin: 'myharness', key: 'runs' } as const
const browse = { plugin: 'myharness', key: 'browse' } as const
const PAGE_SIZE = 5
const TABS = [
  ['progress', 'Progress'],
  ['diagram', 'How it works'],
  ['summary', 'Summary'],
] as const

type View = {
  task: string
  receipt?: Result
  started: number
  head: string
  done: string[]
  stage: { text: string; t: number } | null
  rest: string[]
  plan?: string[]
  round?: number
  final: boolean
  t: number
  meta?: {
    attempt?: string
    revision?: number
    host?: string
    writer_model?: string
    reviewer_model?: string
    review_unavailable?: boolean
  }
}
type DiagramNode = { label: string; layer: string; added?: number; removed?: number; status?: string }
type Shared = Pick<Card, 'proof' | 'files' | 'attempt' | 'revision' | 'phase' | 'round' | 'flow' | 'counts' | 'updates'> & {
  fix?: string
  cause?: string
  place?: string
  owner?: string
}
type Diagram = { solution?: Shared; change?: Record<string, string>; nodes?: DiagramNode[]; mermaid?: string; round?: number }
type Result = {
  attempt?: string
  revision?: number
  task?: string
  solution?: Shared
  status?: string
  rounds?: number
  size?: { added?: number; removed?: number }
  files?: unknown[]
  usage?: { tokens?: number }
  possible_concurrent_files?: string[]
  open_findings?: unknown[]
  removal_candidates?: unknown[]
  restore?: { command?: string }
  stop?: { code?: string; detail?: string; remedy?: string }
}
type Note = { task: string; view: string; at: number }

const matches = (view: View, data?: Result) => matchesRun({ ...view.meta, task: view.task }, data)

const firstLine = (text: string, max = 88): string | undefined => {
  for (const raw of text.split(/\r?\n/)) {
    const clean = raw.trim().replace(/^[#>*•-]+\s*/, '').replace(/\*\*|`/g, '').trim()
    if (clean) {
      return clean.length <= max ? clean : `${clean.slice(0, max - 1).trimEnd()}…`
    }
  }
  return undefined
}

const clock = (seconds: number) => {
  const s = Math.max(0, Math.floor(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

const outcome = (head: string) => String(head || '').split(/[\s:]/, 1)[0].toLowerCase()

const headColor = (card: Card): string | undefined => {
  if (!card.final) {
    return undefined
  }
  if (card.outcome === 'approved') {
    return 'green'
  }
  if (card.outcome === 'needs_attention') {
    return 'yellow'
  }
  if (card.outcome === 'stopped') {
    return 'red'
  }
  return undefined
}

const lineColor = (line: string): string | undefined => {
  const trimmed = line.trimStart()
  if (trimmed.startsWith('tests:')) {
    return trimmed.startsWith('tests: pass') ? 'green' : 'red'
  }
  if (trimmed.startsWith('✓')) {
    return trimmed.toLowerCase().includes('failed') ? 'red' : 'green'
  }
  if (trimmed.startsWith('→')) {
    return 'cyan'
  }
  return undefined
}

const text = (value: unknown): string =>
  typeof value === 'string' ? value : (((value as { text?: string })?.text ?? JSON.stringify(value)) as string)

const summarize = (r: Result): Card['result'] => ({
  status: r.status,
  rounds: r.rounds,
  added: r.size?.added,
  removed: r.size?.removed,
  files: Array.isArray(r.files) ? r.files.length : undefined,
  tokens: r.usage?.tokens,
  concurrent: Array.isArray(r.possible_concurrent_files) ? r.possible_concurrent_files : [],
  findings: (r.open_findings ?? []).map(text),
  removals: (r.removal_candidates ?? []).map(c => {
    const one = c as { path?: string; line?: number; reason?: string }
    return typeof c === 'string' ? c : `${one.path}:${one.line} — ${one.reason}`
  }),
  restore: r.restore?.command,
  stop: r.stop ? `${r.stop.code}: ${r.stop.detail} ${r.stop.remedy ?? ''}`.trim() : undefined,
})

// The card's rows, drawn the same in the pane and under the Bash row.
const stepRows = (Text: any, value: Card) => [
  value.models ? <Text dimColor>{`  models: ${value.models}`}</Text> : null,
  value.task ? <Text dimColor>{`  task: ${value.task}`}</Text> : null,
  value.plan ? <Text dimColor>{`  plan: ${value.plan}`}</Text> : null,
  ...value.lines.map(line => {
    const color = lineColor(line)
    return color ? <Text color={color}>{line}</Text> : <Text dimColor>{line}</Text>
  }),
]

type Flow = NonNullable<Card['flow']>

// Text is writer data. Keep it out of attributes and wrap even a single long identifier.
const glyphWidth = (ch: string) =>
  /[ il.,:;!'|]/.test(ch) ? 5 : /[A-Zmw@%]/.test(ch) ? 14 : ch.charCodeAt(0) > 127 ? 17 : 9

function linesFor(text: string, pixels: number) {
  const lines: string[] = []
  let line = ''
  let width = 0
  let space = -1
  for (const ch of text) {
    const size = glyphWidth(ch)
    if (width + size > pixels) {
      lines.push(space > 0 ? line.slice(0, space) : line)
      line = space > 0 ? line.slice(space + 1) : ''
      width = 0
      for (const c of line) width += glyphWidth(c)
      space = -1
    }
    if (!line && ch === ' ') continue
    if (ch === ' ') space = line.length
    line += ch
    width += size
  }
  if (line) lines.push(line)
  return lines
}

// A decision forks. Only an ordered sequence links one outcome to the next.
// Narrow panes and larger sets of alternatives share a vertical branch on the left.
function flowDiagram(flow: Flow, selected: number, columns: number) {
  const width = Math.max(200, Math.min(780, (columns || 70) * 8))
  const mid = width / 2
  const sequence = flow.kind === 'sequence'
  const split = !sequence && flow.cases.length === 2 && width >= 480
  const accent = '#165b9e'
  const edge = '#82969a'
  const parts: string[] = []
  const path = (d: string, color = edge) =>
    parts.push(`<path d="${d}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>`)
  const box = (x: number, y: number, w: number, label: string, body: string, active = false) => {
    const heading = linesFor(label, w - 34)
    const detail = linesFor(body, w - 34)
    const height = 26 + heading.length * 19 + detail.length * 21
    const fill = active ? '#e9f3ff' : '#ffffff'
    const stroke = active ? accent : '#cdd9db'
    parts.push(
      `<rect x="${x}" y="${y}" width="${w}" height="${height}" rx="10" fill="${fill}" stroke="${stroke}" stroke-width="${active ? 2 : 1}"/>`,
    )
    const write = (raw: string, baseline: number, style: string) => {
      const escaped = raw.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      parts.push(`<text x="${x + 16}" y="${baseline}" ${style}>${escaped}</text>`)
    }
    heading.forEach((s, i) =>
      write(s, y + 23 + i * 19, `font-size="14" font-weight="600" fill="${active ? accent : '#51656a'}"`),
    )
    detail.forEach((s, i) => write(s, y + 26 + heading.length * 19 + i * 21, 'font-size="16" fill="#16292a"'))
    return y + height
  }
  const down = (x: number, y: number, color = edge) => path(`M${x} ${y}v22m-5 -6l5 6 5 -6`, color)
  let bottom = box(10, 10, width - 20, 'Input', flow.input)
  down(mid, bottom)
  bottom = box(10, bottom + 24, width - 20, 'Rule', flow.rule, true)
  const actors = [...new Set([...(flow.before ?? []), ...flow.cases].map(([actor]) => actor))]
  const timeline = (heading: string, steps: Flow['cases']) => {
    bottom = box(10, bottom + 14, width - 20, heading, '')
    const columnWidth = (width - 20) / actors.length
    const lanes = actors.length > 1 && columnWidth >= 100
    if (lanes) {
      const top = bottom + 6
      bottom = Math.max(...actors.map((actor, i) =>
        box(10 + i * columnWidth, top, columnWidth - 4, actor, '')))
    }
    steps.forEach(([actor, action], i) => {
      const x = lanes ? 10 + actors.indexOf(actor) * columnWidth : 10
      bottom = box(x, bottom + 6, lanes ? columnWidth - 4 : width - 20, `${i + 1}. ${actor}`, action)
    })
  }
  if (sequence) {
    if (flow.before?.length) timeline('Before', flow.before)
    timeline(flow.before?.length ? 'After' : 'Steps', flow.cases)
  }
  const fork = bottom + 16
  let spine = fork
  const branch = flow.kind === 'branch'
  if (!sequence && !split) path(`M${mid} ${bottom}V${fork}H20`, branch ? accent : edge)
  if (split) path(`M${mid} ${bottom}V${fork}`, branch ? accent : edge)
  if (!sequence) flow.cases.forEach(([label, outcome], i) => {
    const active = branch && selected === i
    const color = active ? accent : edge
    const title = branch ? `${active ? 'Selected' : 'Case ' + (i + 1)} · ${label}` : label
    if (split) {
      const center = i ? mid * 1.5 : mid * 0.5
      path(`M${mid} ${fork}H${center}`, color)
      down(center, fork, color)
      bottom = Math.max(bottom, box(i * mid + 10, fork + 24, mid - 20, title, outcome, active))
    } else {
      const y = bottom + (i ? 12 : 32)
      path(`M20 ${spine}V${y + 28}`, branch && i <= selected ? accent : edge)
      spine = y + 28
      path(`M20 ${spine}h22m-6 -5l6 5 -6 5`, color)
      bottom = box(44, y, width - 54, title, outcome, active)
    }
  })
  const height = bottom + 10
  const source = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" font-family="Helvetica,Arial,sans-serif"><rect width="${width}" height="${height}" rx="12" fill="#f3f7f7"/>${parts.join('')}</svg>`
  const alt = [flow.input, flow.rule]
  if (flow.before?.length) alt.push('Before', ...flow.before.map(pair => pair.join(' → ')), 'After')
  alt.push(...flow.cases.map(pair => pair.join(' → ')))
  if (flow.kind === 'branch') alt.push('Selected: ' + flow.cases[selected]?.[0])
  return { source, alt: alt.join('. ') }
}

const diagramTab = (
  { Text, Button, Box, Svg }: any,
  columns: number,
  value: Card,
  state: string,
  select: (next: string) => unknown,
) => {
  const flow = value.flow
  const c = value.change ?? {}
  const key = 'diagram:' + value.run + ':' + (value.round ?? 0) + ':'
  const [index, detail] = state.startsWith(key) ? state.slice(key.length).split(':') : []
  const selected = flow?.cases[Number(index)] ? Number(index) : 0
  const expanded = detail === 'open'
  const show = (i: number, open: boolean) => select(key + i + (open ? ':open' : ''))
  const rows = []
  if (value.phase)
    rows.push(<Text dimColor>{value.phase + (value.round ? ' · round ' + value.round : '')}</Text>)
  if (flow) {
    if (flow.question) rows.push(<Text bold>{flow.question}</Text>)
    rows.push(<Text bold>{flow.answer || flow.rule}</Text>)
    if (Svg) {
      if (flow.kind === 'branch' && flow.cases.length > 1) {
        const fit = flow.cases.reduce((n, [label]) => n + label.length + 5, 0) <= columns
        rows.push(
          <Box flexDirection={!fit && columns < 50 ? 'column' : 'row'} gap={1}>
            {flow.cases.map(([label], i) => (
              <Button
                key={'case-' + i}
                variant={i === selected ? 'primary' : 'secondary'}
                onPress={() => show(i, expanded)}
              >
                {fit ? label : 'Case ' + (i + 1)}
              </Button>
            ))}
          </Box>,
        )
      }
      const diagram = flowDiagram(flow, selected, columns)
      rows.push(<Svg source={diagram.source} alt={diagram.alt} />)
    } else {
      rows.push(<Text>{'Example · ' + flow.input}</Text>)
      if (flow.answer && flow.answer !== flow.rule) rows.push(<Text>{'Decision · ' + flow.rule}</Text>)
      if (flow.kind === 'sequence' && flow.before?.length) {
        rows.push(<Text bold>Before</Text>)
        flow.before.forEach(([actor, action], i) => {
          rows.push(<Text>{i + 1 + '. ' + actor + ' → ' + action}</Text>)
        })
        rows.push(<Text bold>After</Text>)
      }
      flow.cases.forEach(([label, outcome], i) => {
        if (flow.kind === 'branch') {
          rows.push(
            <Button
              key={'case-' + i}
              variant={i === selected ? 'primary' : 'secondary'}
              onPress={() => show(i, expanded)}
            >
              {i + 1 + '. ' + label}
            </Button>,
            <Text bold={i === selected}>{'  → ' + outcome}</Text>,
          )
        } else {
          const step = flow.kind === 'sequence' ? i + 1 + '. ' : '• '
          rows.push(<Text>{step + label + ' → ' + outcome}</Text>)
        }
      })
    }
    if (flow.changed) rows.push(<Text>{'Changed · ' + flow.changed}</Text>)
    if (flow.same) rows.push(<Text>{'Unchanged · ' + flow.same}</Text>)
    if (flow.tradeoff) rows.push(<Text>{'Trade-off · ' + flow.tradeoff}</Text>)
  } else if (value.updates?.length) {
    rows.push(<Text bold>Writer’s draft</Text>)
    for (const update of value.updates) rows.push(<Text>{update}</Text>)
  } else if (value.phase === 'updating' && !value.final) {
    rows.push(<Text bold>Waiting for the revised explanation…</Text>)
  } else {
    const summary = c.CHANGE || c.CHOICE || c.CAUSE
    const fallback =
      value.result?.stop ||
      (value.final ? 'No explanation supplied' : 'Waiting for the writer’s explanation…')
    rows.push(<Text bold>{summary || fallback}</Text>)
    if (c.PLACE || c.OWNER) rows.push(<Text dimColor>{c.PLACE || c.OWNER}</Text>)
  }
  const commands = []
  for (const p of value.proof ?? []) {
    const color = p.tone === 'ok' ? 'green' : p.tone === 'bad' ? 'red' : undefined
    const split = /^Tests (?:pass|fail|also failed on base|skipped) · /.test(p.text)
      ? p.text.indexOf(' · ')
      : -1
    if (split >= 0) commands.push(p.text.slice(split + 3))
    rows.push(<Text color={color}>{split >= 0 ? p.text.slice(0, split) : p.text}</Text>)
  }
  const files = value.files ?? []
  if (files.length || flow?.refs?.length || commands.length || value.mermaid) {
    const counts = value.counts
    const total = files.length
      ? ' · ' + files.length + (files.length === 1 ? ' changed file' : ' changed files')
      : ''
    rows.push(
      <Button key="details" variant="secondary" onPress={() => show(selected, !expanded)}>
        {(expanded ? 'Hide details' : 'Show details') + total}
      </Button>,
    )
    if (expanded) {
      for (const command of commands) rows.push(<Text dimColor>{'Test command · ' + command}</Text>)
      for (const ref of flow?.refs ?? []) rows.push(<Text>{'Source · ' + ref}</Text>)
      if (counts) rows.push(<Text bold>{counts.source + ' source · ' + counts.tests + ' tests'}</Text>)
      for (const f of files) rows.push(<Text dimColor>{f.name + ' +' + f.added + ' −' + f.removed}</Text>)
      if (value.mermaid) {
        rows.push(<Text bold>File relationships · Mermaid</Text>, <Text dimColor>{value.mermaid}</Text>)
      }
    }
  }
  return rows
}

const summaryTab = (Text: any, value: Card) => {
  const r = value.result
  const kv = r
    ? [
        r.added != null ? `+${r.added}/-${r.removed ?? 0} lines` : '',
        r.files !== undefined ? `${r.files} file(s)` : '',
        r.rounds != null ? `${r.rounds} round(s)` : '',
        r.tokens != null ? `${r.tokens.toLocaleString()} tokens` : '',
      ].filter(Boolean)
    : []
  return [
    <Text bold>Task</Text>,
    <Text dimColor>{value.request ? `  ${value.request}` : '  (no request text yet)'}</Text>,
    value.clarified ? <Text bold>Clarified with the developer</Text> : null,
    value.clarified ? <Text dimColor>{`  ${value.clarified}`}</Text> : null,
    ...(value.steps && value.steps.length > 0
      ? [
          <Text bold>Plan</Text>,
          ...value.steps.map((step, index) => <Text dimColor>{`  ${index + 1}. ${step}`}</Text>),
        ]
      : []),
    <Text bold>Result</Text>,
    ...(r
      ? [
          kv.length > 0 ? <Text>{`  ${kv.join(' · ')}`}</Text> : null,
          r.stop ? <Text color="red">{`  Stopped (${r.stop})`}</Text> : null,
          ...(r.concurrent ?? []).map(p => <Text color="yellow">{`  Possible concurrent edit: ${p}`}</Text>),
          ...(r.findings ?? []).map(f => <Text color="yellow">{`  finding: ${f}`}</Text>),
          ...(r.removals ?? []).map(f => <Text dimColor>{`  removal candidate: ${f}`}</Text>),
          r.restore ? <Text dimColor>{`  restore: ${r.restore}`}</Text> : null,
        ]
      : [<Text dimColor>{'  appears once the checks and review have finished'}</Text>]),
  ]
}

const runLabel = (v: Card, current: boolean) => {
  if (v.outcome === 'unavailable') return 'Result unavailable'
  if (v.outcome === 'finalizing') return 'Finalizing'
  if (!v.final) return current ? 'Live' : 'Last seen'
  if (v.outcome === 'approved') return 'Approved'
  if (v.outcome === 'stopped') return 'Stopped'
  if (v.outcome === 'needs_attention') return 'Needs attention'
  return 'Finished'
}

// The disk index is scoped by Harness at the start of a named command. Keep only
// titles in state until a user chooses an older run after reopening the chat.
async function previousRuns($: any, view: string, task: string): Promise<RunLink[]> {
  const suffix = '/tasks/' + task + '/progress.view.json'
  if (!view.endsWith('/myharness' + suffix)) return []
  try {
    const scope = JSON.parse(await $.fs.read(view.replace(/progress\.view\.json$/, 'scope.json')))
    if (typeof scope !== 'string' || !/^[0-9a-f]{64}$/.test(scope)) return []
    const dir = view.slice(0, -suffix.length) + '/history/' + scope
    const entries = JSON.parse(await $.fs.read(dir + '/index.json'))
    if (!Array.isArray(entries)) return []
    const links: RunLink[] = []
    for (const entry of entries.reverse()) {
      if (!TASK.test(entry?.task) || !/^[0-9a-f]{32}$/.test(entry?.attempt)) continue
      const run = entry.task + ':' + entry.attempt
      links.push({
        run,
        card: 'saved-' + entry.attempt,
        archive: {
          file: dir + '/' + entry.attempt + '.json',
          title: [entry.worktree, entry.title || entry.task].filter(Boolean).join(' · '),
          label: String(entry.status || 'finished').replace('_', ' '),
          elapsed: clock(entry.elapsed),
          revision: entry.revision,
        },
      })
    }
    return links
  } catch {
    return []
  }
}

async function restoreCard($: any, link: RunLink) {
  if (!link.archive) return
  try {
    const saved = JSON.parse(await $.fs.read(link.archive.file))
    const result = saved.summary
    if (!saved.final || saved.task + ':' + saved.meta?.attempt !== link.run || !matches(saved, result)) return
    if (result?.status !== saved.status || saved.status !== outcome(saved.head)) return
    const solution: Shared = readSolution(saved, result) ?? {}
    const [request, ...answers] = String(saved.spec || '').split('\n\nClarified with the developer:\n')
    const value: Card = {
      run: link.run,
      attempt: result.attempt,
      revision: saved.meta.revision,
      elapsed: link.archive.elapsed,
      final: true,
      status: saved.status,
      outcome: saved.status,
      head: 'harness ' + saved.task + ' · ' + link.archive.elapsed + ' · ' + saved.head,
      task: link.archive.title,
      request,
      clarified: answers.join('\n'),
      steps: saved.plan ?? [],
      lines: [...saved.done, ...saved.rest],
      change: solution.fix ? { CHANGE: solution.fix, PLACE: solution.place ?? '' } : readChange(result),
      files: solution.files,
      proof: solution.proof,
      flow: solution.flow,
      counts: solution.counts,
      phase: solution.phase,
      round: solution.round,
      result: summarize({
        ...result,
        size: { added: result.added, removed: result.removed },
        usage: { tokens: result.tokens },
        open_findings: result.findings,
      }),
    }
    await $.state.set({ plugin: 'myharness', key: 'cards', id: link.card } as const, value)
  } catch {
    // The pane shows an unavailable snapshot if the saved file was removed.
  }
}

// Load only the visible page, from the same session state as the inline cards.
async function historyPage($: any, ui: any, links: RunLink[], choice: Browse, live?: Card | null) {
  const { Box, Button, Text } = ui
  const page = choice.page ?? 0
  const end = links.length - page * PAGE_SIZE
  const rows = []
  for (let n = end; n > Math.max(0, end - PAGE_SIZE); n--) {
    const link = links[n - 1]!
    const { value: saved } = await $.state.get({ plugin: 'myharness', key: 'cards', id: link.card } as const)
    if (!saved && !link.archive) {
      rows.push(<Text dimColor>{`Run ${n} · snapshot unavailable`}</Text>)
      continue
    }
    const current = live?.run === link.run
    const item = link.archive ?? saved
    const revision = item.revision ? ' · rev ' + item.revision : ''
    const label = link.archive?.label ?? runLabel(saved, current)
    rows.push(
      <Button
        key={'run-' + n}
        variant={(choice.pinned ?? live?.run) === link.run ? 'primary' : 'secondary'}
        onPress={async () => {
          if (!current && !saved) await restoreCard($, link)
          await $.state.set(browse, current ? {} : { pinned: link.run })
        }}
      >
        {`Run ${n} · ${label} · ${item.elapsed}${revision}`}
      </Button>,
      <Text>{link.archive?.title || saved?.task || link.run.split(':')[0]}</Text>,
    )
  }
  return (
    <Box flexDirection="column">
      <Box flexDirection="row" gap={1}>
        <Button
          key="history"
          variant="secondary"
          onPress={() => $.state.set(browse, choice.pinned ? { pinned: choice.pinned } : {})}
        >
          Close history
        </Button>
        <Text bold>{`This session · ${links.length} ${links.length === 1 ? 'run' : 'runs'}`}</Text>
      </Box>
      {links.length ? null : <Text dimColor>No recorded runs in this session yet.</Text>}
      {rows}
      <Box flexDirection="row" gap={1}>
        {page > 0 ? (
          <Button key="newer" onPress={() => $.state.set(browse, { ...choice, page: page - 1 })}>
            Newer
          </Button>
        ) : null}
        {end > PAGE_SIZE ? (
          <Button key="older" onPress={() => $.state.set(browse, { ...choice, page: page + 1 })}>
            Older
          </Button>
        ) : null}
      </Box>
    </Box>
  )
}

async function openPane($: any): Promise<boolean> {
  try {
    const placed = await $.ui.open({ id: PANE, title: 'Harness' })
    return placed.isPlaced !== false
  } catch {
    return false // the card and status line remain available
  }
}

export const register: Register = on => {
  let follower: { cancel: () => void } | undefined
  let generation = 0
  let opened = false
  let openedForPrompt = false

  on('session.start', async ($, e, next) => {
    try {
      await $.tool.register({
        name: 'harness_progress',
        description:
          'Show the live Harness progress pane beside the chat. It opens by itself when /harness ' +
          'starts a run, so call this only when the developer asks to see the progress and it is ' +
          'not showing. Do not call it to read the status yourself.',
        isDeferred: false,
      })
    } catch {
      // an older Claude Code: the pane still opens by itself
    }
    return next(e)
  })

  on('tool.run', { tool: 'mcp__myharness__harness_progress' }, async $ => {
    opened = await openPane($)
    const { value } = await $.state.get(panel)
    const text = opened
      ? value
        ? `The Harness progress pane is open. Now: ${value.head}.`
        : 'The Harness progress pane is open, waiting for the run to start.'
      : 'This session has no pane to show it in; the developer can run `harness watch`.'
    return { result: text }
  }).catch(() => ({ deny: 'the Harness progress pane could not open' }))

  // `/harness <request>` puts the pane up at once, before the run starts, and clears the last
  // run's step list from it.
  on('prompt.submit', async ($, e, next) => {
    if (ENTRY.test(e.text)) {
      generation++
      await $.state.set(panel, null)
      if (!(await $.state.get(browse)).value?.pinned) await $.state.set(tab, 'progress')
      opened = await openPane($)
      openedForPrompt = opened
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  on('tool.call', { tool: 'Bash' }, async ($, e, next) => {
    const match = harnessCommand(e.command)
    if (!match) {
      return next(e)
    }
    const isRun = match.verb === 'run'
    const active = ++generation
    const card = { plugin: 'myharness', key: 'cards', id: e.tool_use_id } as const
    const since = await $.clock.now()
    const state = (await $.env.get('XDG_STATE_HOME')) || `${await $.env.get('HOME')}/.local/state`
    // The task this call follows: named in the command, or else the first fresh `latest` note,
    // then kept, so a later run elsewhere never takes over this card.
    let task = match.task
    let source = ''
    let awaitingResult: number | undefined

    const look = async (): Promise<Card | null> => {
      try {
        const found: Note = JSON.parse(
          await $.fs.read(`${state}/myharness/live/${task ?? 'latest'}.json`),
        )
        if (!TASK.test(found.task) || (task && task !== found.task)) return null
        if (!task) {
          if (found.at * 1000 < since - STALE_MS) {
            return null
          }
          task = found.task
        }
        const v: View = JSON.parse(await $.fs.read(found.view))
        if (v.task !== task) return null
        source = found.view
        // A stopped attempt can still be on disk during the first poll of a quick retry.
        const grace = v.meta?.attempt ? 0 : STALE_MS
        if (isRun && v.final && (v.started + v.t) * 1000 < since - grace) {
          return null // the task's earlier run, until this one replaces its step list
        }
        const elapsed = v.final ? v.t : (await $.clock.now()) / 1000 - v.started
        const lines = [...v.done]
        if (v.stage) {
          lines.push(`  → ${v.stage.text} · ${clock(elapsed - v.stage.t)}`)
        }
        lines.push(...v.rest)
        const now = v.stage?.text ?? v.head
        let captured: Diagram | undefined
        try {
          const diagramPath = found.view.replace(/progress\.view\.json$/, 'progress.diagram.json')
          if (diagramPath !== found.view) {
            const parsed: Diagram = JSON.parse(await $.fs.read(diagramPath))
            if (matchesCapture({ ...v.meta, task: v.task, round: v.final ? undefined : v.round }, parsed)) {
              captured = parsed
            }
          }
        } catch {
          captured = undefined
        }
        let taskSummary: string | undefined
        let spec = ''
        try {
          const specPath = found.view.replace(/progress\.view\.json$/, 'spec.md')
          if (specPath !== found.view) {
            const requestPath = v.meta?.attempt ? specPath.replace(/spec\.md$/, 'attempt.md') : specPath
            spec = (await $.fs.read(requestPath)).trim()
            taskSummary = firstLine(spec)
          }
        } catch {
          taskSummary = undefined
        }
        let result: Result | undefined
        if (v.final) {
          try {
            result = v.receipt ??
              JSON.parse(await $.fs.read(found.view.replace(/progress\.view\.json$/, 'result.json')))
          } catch {
            result = undefined
          }
        }
        if (v.final && v.meta?.attempt && (!matches(v, result) || result?.status !== outcome(v.head))) {
          const at = await $.clock.now()
          awaitingResult ??= at
          const expired = at - awaitingResult >= RESULT_WAIT_MS
          const message = expired ? 'Matching result unavailable' : 'Finalizing · waiting for the matching result'
          return {
            run: v.task + ':' + v.meta.attempt,
            attempt: v.meta.attempt,
            revision: v.meta.revision,
            elapsed: clock(elapsed),
            task: taskSummary,
            final: false,
            outcome: expired ? 'unavailable' : 'finalizing',
            head: `harness ${v.task} · ${message}`,
            status: message,
            lines: expired ? [`Run harness status ${v.task} to check the stored result.`] : [],
          }
        }
        awaitingResult = undefined
        if (result && captured && (v.meta?.attempt || captured.round != null) &&
            !matchesCapture(result, captured)) captured = undefined
        const shared: Shared | null = readSolution(v, v.final ? result : captured)
        const fromResult = readChange(result)
        const change = shared?.fix || shared?.cause
          ? { CHANGE: shared.fix || shared.cause, PLACE: shared.place || shared.owner }
          : Object.keys(fromResult).length ? fromResult : readChange(captured)
        const files = Array.isArray(captured?.nodes)
          ? captured.nodes.filter(n => n?.layer === 'changed').map(n =>
              ({ name: n.label, added: n.added ?? 0, removed: n.removed ?? 0 }))
          : undefined
        const marker = '\n\nClarified with the developer:\n'
        const cut = spec.indexOf(marker)
        const reviewer = v.meta?.review_unavailable ? 'Review unavailable' : v.meta?.reviewer_model
        const models =
          v.meta?.writer_model && reviewer
            ? `${v.meta.writer_model} → ${reviewer}`
            : undefined
        return {
          run: v.task + ':' + (v.meta?.attempt || v.started),
          revision: v.meta?.revision,
          elapsed: clock(elapsed),
          head: `harness ${v.task} · ${clock(elapsed)}${v.head ? ` · ${v.head}` : ''}`,
          lines,
          status: `harness · ${now ? `${now} · ` : ''}${clock(elapsed)}`,
          final: v.final,
          outcome: v.final ? outcome(v.head) : undefined,
          models,
          task: taskSummary,
          plan: change.CHANGE ? firstLine(change.CHANGE) : undefined,
          request: cut === -1 ? spec : spec.slice(0, cut).trim(),
          clarified: cut === -1 ? '' : spec.slice(cut + marker.length).trim(),
          steps: Array.isArray(v.plan) ? v.plan.filter(Boolean) : [],
          change,
          files: shared?.files ?? files,
          mermaid: typeof captured?.mermaid === 'string' ? captured.mermaid : undefined,
          proof: shared?.proof,
          flow: shared?.flow,
          counts: shared?.counts,
          phase: shared?.phase ?? ((v.round ?? 0) > 1 && !v.final ? 'updating' : undefined),
          updates: shared?.updates,
          round: shared?.round ?? v.round,
          attempt: v.meta?.attempt,
          result: result && summarize(result),
        }
      } catch {
        return null // not started yet, or no step list: nothing to draw
      }
    }

    // A look that ends after a newer one began must not cover it.
    let asked = 0
    let written = 0
    let observed: string | undefined
    const watch = async (): Promise<Card | null> => {
      const mine = ++asked
      const seen = await look()
      if (seen && mine > written) {
        // A rerun reuses the same files. Never overwrite an earlier command's card with it.
        if (observed && observed !== seen.run) return null
        written = mine
        await $.state.set(card, seen)
        if (active === generation) {
          await $.state.set(panel, seen)
          $.ui.status(seen.final || seen.outcome === 'unavailable' ? undefined : seen.status)
        }
        // Only a task named in this chat is proof of membership. The global latest
        // note may come from another window. Index once per command, never per tick.
        if (!observed && match.task && active === generation) {
          const { value: links = [] } = await $.state.get(runs)
          const disk = await previousRuns($, source, match.task)
          if (active !== generation || mine !== written) return seen
          const known = new Set(links.map(link => link.run))
          const updated = [...disk.filter(link => !known.has(link.run)), ...links]
          const index = updated.findIndex(link => link.run === seen.run)
          updated[index < 0 ? updated.length : index] = { run: seen.run, card: e.tool_use_id }
          await $.state.set(runs, updated)
        }
        observed = seen.run
      }
      return seen
    }

    // The pane follows the run to its result, not just while this command lasts: a run started
    // in the background, or one that ends this command with `still running`, goes on.
    follower?.cancel()
    // A prompt and its first run share one open. A later run may need a new
    // pane, but polling the same run must respect a manually closed panel.
    if (isRun && !openedForPrompt) {
      await $.state.set(panel, null)
      if (!(await $.state.get(browse)).value?.pinned) await $.state.set(tab, 'progress')
    }
    if (!opened || (isRun && !openedForPrompt)) opened = await openPane($)
    if (isRun) openedForPrompt = false
    const startedAt = since
    let endedAt = 0
    let isBusy = false
    const timer = $.clock.every(POLL_MS, () => {
      if (isBusy) {
        return
      }
      isBusy = true
      void watch()
        .then(async seen => {
          const at = await $.clock.now()
          if (seen?.final || seen?.outcome === 'unavailable' || at - startedAt > FOLLOW_MS || (endedAt && !seen && at - endedAt > IDLE_MS)) {
            timer.cancel()
          }
        })
        .catch(() => undefined) // the next look tries again
        .finally(() => {
          isBusy = false
        })
    })
    follower = timer
    try {
      return await next(e)
    } finally {
      endedAt = await $.clock.now()
      const seen = await watch() // the card keeps the run's final state under the row
      if (seen?.final) {
        timer.cancel()
      }
      if (active === generation && (!seen || seen.final)) {
        $.ui.status(undefined)
      }
    }
  }).catch(($, e, next) => next(e)) // progress never stops the command; replay-safe once it ran

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button, Svg } = $.ui.resolve(e) as any
    const { value: live } = await $.state.get(panel)
    const waiting = <Text dimColor>harness: waiting for the run to start…</Text>
    const { value: links = [] } = await $.state.get(runs)
    const { value: choice = {} } = await $.state.get(browse)
    if (choice.page !== undefined) return historyPage($, { Box, Button, Text }, links, choice, live)
    const index = links.findIndex(link => link.run === (choice.pinned ?? live?.run))
    const value =
      choice.pinned && index >= 0
        ? (await $.state.get({ plugin: 'myharness', key: 'cards', id: links[index]!.card } as const)).value
        : live
    const picker = (
      <Box flexDirection="row" gap={1}>
        <Button key="history" variant="secondary" onPress={() => $.state.set(browse, { ...choice, page: 0 })}>
          {`History (${links.length})`}
        </Button>
        {index >= 0 ? <Text bold>{`Run ${index + 1}${choice.pinned ? ' · saved' : ''}`}</Text> : null}
        {choice.pinned ? (
          <Button key="latest" variant="primary" onPress={() => $.state.set(browse, {})}>
            {live?.final ? 'Latest run' : 'Back to live'}
          </Button>
        ) : null}
      </Box>
    )
    if (!value)
      return (
        <Box flexDirection="column">
          {picker}
          {choice.pinned ? <Text>Snapshot unavailable</Text> : waiting}
        </Box>
      )
    const color = headColor(value)
    if (e.props.placement === 'widget' && !choice.pinned)
      return (
        <Box flexDirection="column">
          {picker}
          <Text bold color={color}>{value.head}</Text>
          {value.final ? null : <Text dimColor>{value.status}</Text>}
        </Box>
      )
    const { value: current = 'progress' } = await $.state.get(tab)
    const shown = current.split(':')[0]
    return (
      <Box flexDirection="column">
        {picker}
        <Box flexDirection="row" gap={1}>
          {TABS.map(([id, label]) => (
            <Button
              key={`tab-${id}`}
              variant={shown === id ? 'primary' : 'secondary'}
              onPress={() => $.state.set(tab, id)}
            >
              {label}
            </Button>
          ))}
        </Box>
        <Text bold color={color}>
          {value.head}
        </Text>
        {shown === 'diagram'
          ? diagramTab(
              { Text, Button, Box, Svg: e.surface === 'desktop' ? Svg : undefined },
              e.props.bodyColumns,
              value,
              current,
              next => $.state.set(tab, next),
            )
          : shown === 'summary'
            ? summaryTab(Text, value)
            : stepRows(Text, value)}
      </Box>
    )
  })

  on('ui.render', { component: 'ToolUse' }, async ($, e, next) => {
    if (e.props.tool !== 'Bash') {
      return next(e)
    }
    const { value } = await $.state.get({
      plugin: 'myharness',
      key: 'cards',
      id: e.props.tool_use_id,
    } as const)
    if (!value) {
      return next(e)
    }
    const { Box, Text, Button } = $.ui.resolve(e)

    return (
      <Box flexDirection="column">
        {await next(e)}
        <Box flexDirection="column" borderStyle="round" paddingLeft={1} paddingRight={1}>
          <Text bold color={headColor(value)}>
            {value.head}
          </Text>
          {stepRows(Text, value)}
          <Button
            key="open-history"
            variant="secondary"
            onPress={async () => {
              const { value: choice } = await $.state.get(browse)
              await $.state.set(browse, { ...choice, page: 0 })
              opened = await openPane($)
            }}
          >
            History
          </Button>
        </Box>
      </Box>
    )
  })
}
