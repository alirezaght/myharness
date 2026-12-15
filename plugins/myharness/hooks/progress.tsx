import type { Register } from 'claude-code'

import type { Card } from '../types'

// Harness's live step list (#318): a pane beside the chat that opens by itself when a `/harness`
// request is sent or a `harness run` starts, a card under the Bash row of the run, and the status
// line. It reads the step list the run writes (`progress.view.json`), found through the note
// `harness run` and `wait` leave in Harness's state folder; it costs no model tokens. The pane
// keeps following the run after its command ends or moves to the background, until the result.

// `harness` in command position: `harness run <task>`, `"…/scripts/harness" wait --wait 30 <task>`,
// `cd x && FOO=1 harness run --spec-file -`, `'/a b/harness' run`; never `git commit -m "fix harness
// run"` or `grep "harness wait"`
const HARNESS =
  /(?:^|[;&|(\n])\s*(?:\w+=\S*\s+)*(?:"[^"\n]*\/|'[^'\n]*\/|[\w./${}~-]*\/)?harness["']?\s+(run|wait)\b([^;&|\n]*)/
const TASK = /(?:^|\s)(t\d{8}-\d{6}-[0-9a-f]{6})(?=\s|$)/
const ENTRY = /^\s*[/$](?:myharness:)?harness(?:\s|$)/ // a `/harness <request>` prompt
const PANE = 'harness'
const POLL_MS = 1000
const STALE_MS = 5000 // a note or result older than the call is an earlier run's
const FOLLOW_MS = 3 * 60 * 60 * 1000 // the longest a run is followed
const IDLE_MS = 2 * 60 * 1000 // how long after its command a run with no step list is waited for
const panel = { plugin: 'myharness', key: 'panel' } as const
const tab = { plugin: 'myharness', key: 'tab' } as const
const TABS = [
  ['progress', 'Progress'],
  ['diagram', 'Diagram'],
  ['summary', 'Summary'],
] as const

type View = {
  task: string
  started: number
  head: string
  done: string[]
  stage: { text: string; t: number } | null
  rest: string[]
  plan?: string[]
  final: boolean
  t: number
  meta?: {
    host?: string
    writer_model?: string
    reviewer_model?: string
  }
}
type DiagramNode = { label: string; layer: string; added?: number; removed?: number; status?: string }
type Diagram = { change?: Record<string, string>; nodes?: DiagramNode[] }
type Result = {
  status?: string
  rounds?: number
  size?: { added?: number; removed?: number }
  files?: unknown[]
  usage?: { tokens?: number }
  open_findings?: unknown[]
  removal_candidates?: unknown[]
  restore?: { command?: string }
  stop?: { code?: string; detail?: string; remedy?: string }
}
type Note = { task: string; view: string; at: number }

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

const headColor = (card: Card): string | undefined => {
  if (!card.final) {
    return undefined
  }
  if (card.head.includes('APPROVED')) {
    return 'green'
  }
  if (card.head.includes('NEEDS_ATTENTION')) {
    return 'yellow'
  }
  if (card.head.includes('STOPPED')) {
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


// The Diagram tab: the solution at a glance, as Cause → Fix → Proof, then the files it touches.
// Drawn from what the run already holds (the writer's CHANGE block, the changed files, the test
// and review outcome); it costs no model tokens.
const esc = (t: string) => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
const wrap = (text: string, width: number, lines: number): string[] => {
  const out: string[] = []
  let line = ''
  for (const word of text.replace(/\s+/g, ' ').trim().split(' ')) {
    if (line && line.length + 1 + word.length > width) {
      out.push(line)
      line = word
    } else {
      line = line ? `${line} ${word}` : word
    }
  }
  if (line) {
    out.push(line)
  }
  return out.length > lines ? [...out.slice(0, lines - 1), `${out[lines - 1]!.slice(0, width - 1)}…`] : out
}
const mid = (t: string, n: number) =>
  t.length > n ? `${t.slice(0, Math.ceil((n - 1) / 2))}…${t.slice(t.length - Math.floor((n - 1) / 2))}` : t
const one = (text?: string) => (text ?? '').replace(/^[-\s]+/, '')

const proofLines = (value: Card): { text: string; tone: 'ok' | 'bad' | 'wait' }[] => {
  const r = value.result
  const tests =
    value.tests === 'pass'
      ? { text: 'Tests pass', tone: 'ok' as const }
      : value.tests === 'fail'
        ? { text: 'Tests fail', tone: 'bad' as const }
        : { text: 'Tests not run yet', tone: 'wait' as const }
  const review = !r
    ? { text: 'Review pending', tone: 'wait' as const }
    : r.stop
      ? { text: 'Stopped', tone: 'bad' as const }
      : (r.findings ?? []).length > 0
        ? { text: `${r.findings!.length} open finding(s)`, tone: 'bad' as const }
        : { text: `Review: ${r.status ?? 'done'}`, tone: 'ok' as const }
  return [tests, review]
}

const fileChips = (value: Card) => (value.files ?? []).map(f => `${f.name} +${f.added} −${f.removed}`)

function solutionSvg(value: Card): string {
  const c = value.change ?? {}
  const W = 236
  const GAP = 44
  const X = [20, 20 + W + GAP, 20 + 2 * (W + GAP)]
  const TOP = 40
  const H = 176
  const files = fileChips(value)
  const chipRows = Math.ceil(Math.min(files.length, 9) / 3)
  const height = TOP + H + (chipRows > 0 ? 30 + chipRows * 30 : 0) + 24
  const width = X[2]! + W + 20
  const out: string[] = [
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" font-family="-apple-system,Helvetica,Arial,sans-serif">`,
    '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto"><path d="M0 0L10 5L0 10z" fill="#64748b"/></marker></defs>',
    `<rect width="${width}" height="${height}" rx="10" fill="#ffffff" stroke="#e2e8f0"/>`,
  ]
  const proof = proofLines(value)
  const tone = { ok: '#15803d', bad: '#b91c1c', wait: '#64748b' }
  const cards: { x: number; title: string; fill: string; edge: string; body: string[]; note: string }[] = [
    {
      x: X[0]!,
      title: 'CAUSE',
      fill: '#fef2f2',
      edge: '#dc2626',
      body: wrap(one(c.CAUSE) || 'the writer states the cause first', 32, 5),
      note: c.OWNER ? `owner: ${one(c.OWNER)}` : '',
    },
    {
      x: X[1]!,
      title: 'FIX',
      fill: '#eff6ff',
      edge: '#2563eb',
      body: wrap(one(c.CHANGE) || one(c.CHOICE) || 'the smallest change that fixes it', 32, 5),
      note: c.PLACE ? `where: ${one(c.PLACE)}` : c.REUSE ? `reuses: ${one(c.REUSE)}` : '',
    },
    { x: X[2]!, title: 'PROOF', fill: '#f0fdf4', edge: '#16a34a', body: [], note: '' },
  ]
  out.push(`<text x="20" y="26" font-size="12" font-weight="700" fill="#0f172a">${esc(wrap(value.task ?? value.head, 90, 1)[0] ?? '')}</text>`)
  cards.forEach((card, i) => {
    out.push(`<rect x="${card.x}" y="${TOP}" width="${W}" height="${H}" rx="10" fill="${card.fill}" stroke="${card.edge}" stroke-width="1.5"/>`)
    out.push(`<text x="${card.x + 14}" y="${TOP + 22}" font-size="11" font-weight="700" letter-spacing=".08em" fill="${card.edge}">${card.title}</text>`)
    if (i < 2) {
      card.body.forEach((line, n) => {
        out.push(`<text x="${card.x + 14}" y="${TOP + 46 + n * 18}" font-size="12.5" fill="#0f172a">${esc(line)}</text>`)
      })
      if (card.note) {
        wrap(card.note, 36, 2).forEach((line, n) => {
          out.push(`<text x="${card.x + 14}" y="${TOP + H - 30 + n * 14}" font-size="11" fill="#475569">${esc(mid(line, 36))}</text>`)
        })
      }
    } else {
      proof.forEach((line, n) => {
        out.push(`<text x="${card.x + 14}" y="${TOP + 50 + n * 26}" font-size="14" font-weight="600" fill="${tone[line.tone]}">${line.tone === 'ok' ? '✓' : line.tone === 'bad' ? '✗' : '…'} ${esc(line.text)}</text>`)
      })
      const r = value.result
      const size = r?.added !== undefined ? `+${r.added} −${r.removed ?? 0} lines` : ''
      const count = value.files ? `${value.files.length} file(s)` : ''
      out.push(`<text x="${card.x + 14}" y="${TOP + H - 14}" font-size="11" fill="#475569">${esc([count, size].filter(Boolean).join(' · '))}</text>`)
    }
    if (i < 2) {
      const x1 = card.x + W
      out.push(`<path d="M${x1 + 4} ${TOP + H / 2} L${x1 + GAP - 6} ${TOP + H / 2}" stroke="#64748b" stroke-width="2" fill="none" marker-end="url(#a)"/>`)
    }
  })
  if (files.length > 0) {
    const y0 = TOP + H + 24
    out.push(`<text x="20" y="${y0}" font-size="11" font-weight="700" letter-spacing=".08em" fill="#64748b">FILES</text>`)
    files.slice(0, 9).forEach((chip, n) => {
      const x = 20 + (n % 3) * (W + GAP)
      const y = y0 + 10 + Math.floor(n / 3) * 30
      out.push(`<rect x="${x}" y="${y}" width="${W}" height="24" rx="6" fill="#f1f5f9" stroke="#cbd5e1"/>`)
      out.push(`<text x="${x + 10}" y="${y + 16}" font-size="11.5" fill="#0f172a">${esc(chip.length > 36 ? `${chip.slice(0, 16)}…${chip.slice(-19)}` : chip)}</text>`)
    })
    if (files.length > 9) {
      out.push(`<text x="${width - 20}" y="${y0}" font-size="11" text-anchor="end" fill="#64748b">+${files.length - 9} more</text>`)
    }
  }
  out.push('</svg>')
  return out.join('')
}

const diagramTab = (Text: any, value: Card, Svg?: any) => {
  const c = value.change ?? {}
  if (!c.CAUSE && !c.CHANGE && !c.CHOICE) {
    return [
      <Text dimColor>{'  The solution is drawn once the writer has stated its cause and change.'}</Text>,
      value.task ? <Text dimColor>{`  task: ${value.task}`}</Text> : null,
    ]
  }
  if (Svg) {
    const proof = proofLines(value)
    return [
      <Svg
        source={solutionSvg(value)}
        alt={`Cause: ${one(c.CAUSE)}. Fix: ${one(c.CHANGE) || one(c.CHOICE)}. ${proof.map(p => p.text).join(', ')}.`}
      />,
    ]
  }
  const proof = proofLines(value)
  return [
    <Text color="red">{`  cause  ${one(c.CAUSE)}`}</Text>,
    c.OWNER ? <Text dimColor>{`         owner: ${one(c.OWNER)}`}</Text> : null,
    <Text color="cyan">{`  fix    ${one(c.CHANGE) || one(c.CHOICE)}`}</Text>,
    c.PLACE ? <Text dimColor>{`         where: ${one(c.PLACE)}`}</Text> : null,
    <Text color={proof.every(p => p.tone === 'ok') ? 'green' : undefined}>{`  proof  ${proof.map(p => p.text).join(' · ')}`}</Text>,
    ...(fileChips(value).length > 0 ? [<Text dimColor>{`  files  ${fileChips(value).join(', ')}`}</Text>] : []),
  ]
}

const summaryTab = (Text: any, value: Card) => {
  const r = value.result
  const kv = r
    ? [
        r.added !== undefined ? `+${r.added}/-${r.removed ?? 0} lines` : '',
        r.files !== undefined ? `${r.files} file(s)` : '',
        r.rounds !== undefined ? `${r.rounds} round(s)` : '',
        r.tokens !== undefined ? `${r.tokens.toLocaleString()} tokens` : '',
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
          ...(r.findings ?? []).map(f => <Text color="yellow">{`  finding: ${f}`}</Text>),
          ...(r.removals ?? []).map(f => <Text dimColor>{`  removal candidate: ${f}`}</Text>),
          r.restore ? <Text dimColor>{`  restore: ${r.restore}`}</Text> : null,
        ]
      : [<Text dimColor>{'  appears once the checks and review have finished'}</Text>]),
  ]
}

let isOpened = false // this module has put the pane up since it loaded
let follower: { cancel: () => void } | undefined // the one run the pane follows

async function openPane($: any): Promise<boolean> {
  isOpened = true
  try {
    const placed = await $.ui.open({ id: PANE, title: 'Harness' })
    return placed.isPlaced !== false
  } catch {
    return false // no surface seats a pane here: the card and status line remain
  }
}

export const register: Register = on => {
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
    const isPlaced = await openPane($)
    const { value } = await $.state.get(panel)
    const text = isPlaced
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
      await $.state.set(panel, null)
      await $.state.set(tab, 'progress')
      await openPane($)
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  on('tool.call', { tool: 'Bash' }, async ($, e, next) => {
    const match = HARNESS.exec(e.command)
    if (!match) {
      return next(e)
    }
    const isRun = match[1] === 'run'
    const card = { plugin: 'myharness', key: 'cards', id: e.tool_use_id } as const
    const since = await $.clock.now()
    const state = (await $.env.get('XDG_STATE_HOME')) || `${await $.env.get('HOME')}/.local/state`
    // The task this call follows: named in the command, or else the first fresh `latest` note,
    // then kept, so a later run elsewhere never takes over this card.
    let task = TASK.exec(match[2] ?? '')?.[1]

    const look = async (): Promise<Card | null> => {
      try {
        const found: Note = JSON.parse(
          await $.fs.read(`${state}/myharness/live/${task ?? 'latest'}.json`),
        )
        if (!task) {
          if (found.at * 1000 < since - STALE_MS) {
            return null
          }
          task = found.task
        }
        const v: View = JSON.parse(await $.fs.read(found.view))
        if (isRun && v.final && (v.started + v.t) * 1000 < since - STALE_MS) {
          return null // the task's earlier run, until this one replaces its step list
        }
        const elapsed = v.final ? v.t : (await $.clock.now()) / 1000 - v.started
        const lines = [...v.done]
        if (v.stage) {
          lines.push(`  → ${v.stage.text} · ${clock(elapsed - v.stage.t)}`)
        }
        lines.push(...v.rest)
        const now = v.stage?.text ?? v.head
        let planSummary: string | undefined
        let change: Record<string, string> | undefined
        let files: Card['files']
        let tests: Card['tests']
        try {
          const diagramPath = found.view.replace(/progress\.view\.json$/, 'progress.diagram.json')
          if (diagramPath !== found.view) {
            const parsed: Diagram = JSON.parse(await $.fs.read(diagramPath))
            change = parsed.change
            const nodes = Array.isArray(parsed.nodes) ? parsed.nodes : []
            files = nodes
              .filter(n => n.layer === 'changed')
              .map(n => ({ name: n.label, added: n.added ?? 0, removed: n.removed ?? 0 }))
            const t = nodes.filter(n => n.layer === 'tests')
            tests = t.some(n => n.status === 'fail') ? 'fail' : t.some(n => n.status === 'pass') ? 'pass' : 'unknown'
            if (parsed.change?.CHANGE) {
              planSummary = firstLine(parsed.change.CHANGE)
            }
          }
        } catch {
          change = undefined
        }
        let taskSummary: string | undefined
        let spec = ''
        try {
          const specPath = found.view.replace(/progress\.view\.json$/, 'spec.md')
          if (specPath !== found.view) {
            spec = (await $.fs.read(specPath)).trim()
            taskSummary = firstLine(spec)
          }
        } catch {
          taskSummary = undefined
        }
        let result: Result | undefined
        if (v.final) {
          try {
            result = JSON.parse(await $.fs.read(found.view.replace(/progress\.view\.json$/, 'result.json')))
          } catch {
            result = undefined
          }
        }
        const marker = '\n\nClarified with the developer:\n'
        const cut = spec.indexOf(marker)
        const models =
          v.meta?.writer_model && v.meta?.reviewer_model
            ? `${v.meta.writer_model} → ${v.meta.reviewer_model}`
            : undefined
        return {
          head: `harness ${v.task} · ${clock(elapsed)}${v.head ? ` · ${v.head}` : ''}`,
          lines,
          status: `harness · ${now ? `${now} · ` : ''}${clock(elapsed)}`,
          final: v.final,
          models,
          task: taskSummary,
          plan: planSummary,
          request: cut === -1 ? spec : spec.slice(0, cut).trim(),
          clarified: cut === -1 ? '' : spec.slice(cut + marker.length).trim(),
          steps: Array.isArray(v.plan) ? v.plan.filter(Boolean) : [],
          change: change ?? {},
          files,
          tests,
          result: result && summarize(result),
        }
      } catch {
        return null // not started yet, or no step list: nothing to draw
      }
    }

    // A look that ends after a newer one began must not cover it.
    let asked = 0
    let written = 0
    const watch = async (): Promise<Card | null> => {
      const mine = ++asked
      const seen = await look()
      if (seen && mine > written) {
        written = mine
        await $.state.set(card, seen)
        await $.state.set(panel, seen)
        $.ui.status(seen.final ? undefined : seen.status)
      }
      return seen
    }

    // The pane follows the run to its result, not just while this command lasts: a run started
    // in the background, or one that ends this command with `still running`, goes on.
    follower?.cancel()
    if (!isOpened) {
      void openPane($)
    }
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
          if (seen?.final || at - startedAt > FOLLOW_MS || (endedAt && !seen && at - endedAt > IDLE_MS)) {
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
      if (!seen || seen.final) {
        $.ui.status(undefined)
      }
    }
  }).catch(($, e, next) => next(e)) // progress never stops the command; replay-safe once it ran

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button, Svg } = $.ui.resolve(e) as any
    const { value } = await $.state.get(panel)
    if (!value) {
      return (
        <Box flexDirection="column">
          <Text dimColor>harness: waiting for the run to start…</Text>
        </Box>
      )
    }
    const color = headColor(value)
    if (e.props.placement === 'widget') {
      return (
        <Box flexDirection="column">
          <Text bold color={color}>
            {value.head}
          </Text>
          {value.final ? null : <Text dimColor>{value.status}</Text>}
        </Box>
      )
    }
    const { value: shown = 'progress' } = await $.state.get(tab)
    return (
      <Box flexDirection="column">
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
          ? diagramTab(Text, value, e.surface === 'terminal' ? undefined : Svg)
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
    })
    if (!value) {
      return next(e)
    }
    const { Box, Text } = $.ui.resolve(e)

    return (
      <Box flexDirection="column">
        {await next(e)}
        <Box flexDirection="column" borderStyle="round" paddingLeft={1} paddingRight={1}>
          <Text bold color={headColor(value)}>
            {value.head}
          </Text>
          {stepRows(Text, value)}
        </Box>
      </Box>
    )
  })
}
