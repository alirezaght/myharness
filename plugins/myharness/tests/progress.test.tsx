import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const TASK = 't20261208-110821-1761c2'
const LIVE = '/home/dev/.local/state/myharness/live'
const VIEW = '/repo/.git/myharness/tasks/t20261208-110821-1761c2/progress.view.json'
const ROW = {
  plugin: 'myharness',
  component: 'ToolUse',
  props: { tool: 'Bash', input: {}, isRunning: true, isErrored: false, isInterrupted: false },
} as const

const running = {
  task: TASK,
  started: 890, // seconds since the epoch: the run is 110 s old at 1000 s
  head: '',
  done: ['  ✓ writer, round 1: done (1:40)'],
  stage: { text: 'checks and review (fable)', t: 100 },
  rest: ['  tests: 1 failed, 1 passed — test_edges: assert 5 == 0'],
  final: false,
  t: 100,
}
const finished = {
  ...running,
  head: 'APPROVED · 1 round(s) · 2,220 tokens',
  done: [...running.done, '  ✓ review (fable): APPROVE, 0 finding(s) (0:20)'],
  stage: null,
  rest: [],
  final: true,
  t: 130,
}

function world(on: On, files: Record<string, unknown>, isPlaced = true) {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.env(on, { HOME: '/home/dev' })
  let reads = 0
  on('fs.read', (_, e) => {
    reads += 1
    if (!(e.path in files)) {
      throw new Error(`ENOENT: ${e.path}`)
    }
    const raw = files[e.path]
    return { value: typeof raw === 'string' ? raw : JSON.stringify(raw) }
  })
  const opened: string[] = []
  on('ui.open', (_, e) => {
    opened.push(e.id)
    return { value: isPlaced ? { isPlaced } : { isPlaced, reason: 'no surface' } }
  })
  const statuses: (string | undefined)[] = []
  on('ui.status', (_, e) => {
    statuses.push(e.text)
    return { value: undefined }
  })
  let id = ''
  on('tool.call', async (_, e) => {
    id = e.tool_use_id
    await clock.sleep(5000) // the command runs for five seconds
    return { result: {} }
  })
  return { clock, statuses, opened, id: () => id, reads: () => reads }
}

test('a running harness run shows its live step list under the row and in the status line', async ($, on) => {
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: running,
  }
  const w = world(on, files)
  const call = $.tool.call({ tool: 'Bash', command: `"/plugins/myharness/scripts/harness" run ${TASK}` })
  await w.clock.advance(1000)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...ROW, surface, props: { ...ROW.props, tool_use_id: w.id() } })
    expect((await ui.find({ type: 'Text', text: /^harness / }))?.text).toBe(`harness ${TASK} · 1:51`)
    expect((await ui.find({ type: 'Text', text: /→/ }))?.text).toBe(
      '  → checks and review (fable) · 0:11',
    )
    expect((await ui.find({ type: 'Text', text: /tests:/ }))?.text).toBe(
      '  tests: 1 failed, 1 passed — test_edges: assert 5 == 0',
    )
    await ui.unmount()
  }
  expect(w.statuses.at(-1)).toBe('harness · checks and review (fable) · 1:51')

  // the run ends: the card keeps its final state and the status line is cleared
  files[VIEW] = finished
  await w.clock.advance(5000)
  await call
  const ui = await $.ui.mount({
    ...ROW,
    surface: 'desktop',
    props: { ...ROW.props, isRunning: false, tool_use_id: w.id() },
  })
  expect((await ui.find({ type: 'Text', text: /^harness / }))?.text).toBe(
    `harness ${TASK} · 2:10 · APPROVED · 1 round(s) · 2,220 tokens`,
  )
  expect(await ui.find({ type: 'Text', text: /→/ })).toBeUndefined()
  expect(w.statuses.at(-1)).toBeUndefined()
  await ui.unmount()
})

test('a harness run with no step list yet draws nothing of its own', async ($, on) => {
  const w = world(on, {})
  const harness = $.tool.call({ tool: 'Bash', command: 'harness run --spec-file -' })
  await w.clock.advance(6000)
  await harness
  const ui = await $.ui.mount({ ...ROW, surface: 'terminal', props: { ...ROW.props, tool_use_id: w.id() } })
  expect(await ui.find({ type: 'Text', text: /^harness / })).toBeUndefined()
  await ui.unmount()
})

test('a command that only mentions harness draws nothing, even while a run is live', async ($, on) => {
  const w = world(on, {
    [`${LIVE}/latest.json`]: { task: TASK, view: VIEW, at: 1000 },
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: running,
  })
  for (const command of [
    'git commit -m "fix harness run output"',
    'grep -rn "harness wait" .',
    `echo harness run ${TASK}`,
    `H="/bin/other" && "$H" run ${TASK}`,
    `H=/scripts/harness && H=/bin/other && "$H" run ${TASK}`,
    `H=/scripts/harness && "$OTHER" run ${TASK}`,
    `H=/scripts/harness && echo "$H" wait ${TASK}`,
    `harness amend ${TASK} <<'END'\nharness run ${TASK}\nEND`,
  ]) {
    const call = $.tool.call({ tool: 'Bash', command })
    await w.clock.advance(3000)
    const ui = await $.ui.mount({ ...ROW, surface: 'desktop', props: { ...ROW.props, tool_use_id: w.id() } })
    expect(await ui.find({ type: 'Text', text: /^harness / })).toBeUndefined()
    await ui.unmount()
    await w.clock.advance(3000)
    await call
  }
  expect(w.reads()).toBe(0)
  expect(w.statuses).toEqual([])
  expect(w.opened).toEqual([])
})

test('a launcher stored in a shell variable opens the pane and tracks the named run after an amendment', async ($, on) => {
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: running,
  })
  const command = `cd /repo && H="/Users/dev/Application Support/Claude/scripts/harness" && "$H" amend ${TASK} <<'EOF'
Use the chosen option.
EOF
"$H" run ${TASK} --intake answered --plugin-wait`
  const call = $.tool.call({ tool: 'Bash', command })
  await w.clock.advance(1000)
  expect(w.opened).toEqual(['harness'])
  const pane = await $.ui.mount({ ...PANE, surface: 'desktop' })
  const row = await $.ui.mount({ ...ROW, surface: 'desktop', props: { ...ROW.props, tool_use_id: w.id() } })
  for (const ui of [pane, row]) {
    expect((await ui.find({ type: 'Text', text: /^harness / }))?.text).toContain(TASK)
    expect((await ui.find({ type: 'Text', text: /→/ }))?.text).toContain('checks and review')
    await ui.unmount()
  }
  await w.clock.advance(5000)
  await call
})

test('each new run can open a pane in the same session, waits do not reopen it', async ($, on) => {
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: running,
  })
  for (const command of [
    `cd /repo && H="/my plugins/scripts/harness" && "$H" run ${TASK} --plugin-wait`,
    `tool='/my plugins/scripts/harness'; "\${tool}" wait ${TASK} --plugin-wait`,
    `harness run ${TASK}`,
  ]) {
    const calls = w.reads()
    const call = $.tool.call({ tool: 'Bash', command })
    await w.clock.advance(6000)
    await call
    expect(w.reads()).toBeGreaterThan(calls)
    expect(w.statuses.at(-1)).toMatch(/checks and review/)
  }
  expect(w.opened).toEqual(['harness', 'harness'])
})

test('the card stays with its own run when another run starts meanwhile, and stops looking once it is over', async ($, on) => {
  const OTHER = 't20261208-120000-abcdef'
  const OTHER_VIEW = `/repo/.git/myharness/tasks/${OTHER}/progress.view.json`
  const files: Record<string, unknown> = {
    [`${LIVE}/latest.json`]: { task: TASK, view: VIEW, at: 1000 },
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: running,
  }
  const w = world(on, files)
  const call = $.tool.call({ tool: 'Bash', command: 'harness run --spec-file - <<EOF' })
  await w.clock.advance(1000)
  // a second run, elsewhere, now owns `latest`
  files[`${LIVE}/latest.json`] = { task: OTHER, view: OTHER_VIEW, at: 1001 }
  files[OTHER_VIEW] = { ...running, task: OTHER, stage: { text: 'writer, round 1', t: 2 } }
  await w.clock.advance(5000)
  await call
  const ui = await $.ui.mount({ ...ROW, surface: 'terminal', props: { ...ROW.props, tool_use_id: w.id() } })
  expect((await ui.find({ type: 'Text', text: /^harness / }))?.text).toMatch(`harness ${TASK} · `)
  expect((await ui.find({ type: 'Text', text: /→/ }))?.text).toMatch('checks and review (fable)')
  await ui.unmount()
  // the run is still going when its command ends (a background run): it is followed to its result
  const during = w.reads()
  await w.clock.advance(3000)
  expect(w.reads()).toBeGreaterThan(during)
  files[VIEW] = finished
  await w.clock.advance(3000)
  const after = w.reads()
  await w.clock.advance(10_000)
  expect(w.reads()).toBe(after)
})

test('a task id after flags picks that run, not the latest one', async ($, on) => {
  const OTHER = 't20261208-120000-abcdef'
  const OTHER_VIEW = `/repo/.git/myharness/tasks/${OTHER}/progress.view.json`
  const w = world(on, {
    [`${LIVE}/latest.json`]: { task: OTHER, view: OTHER_VIEW, at: 1000 },
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: running,
    [OTHER_VIEW]: { ...running, task: OTHER },
  })
  const call = $.tool.call({
    tool: 'Bash',
    command: `cd /repo && "/Users/dev/my plugins/myharness/scripts/harness" wait --wait 150 ${TASK}`,
  })
  await w.clock.advance(1000)
  const ui = await $.ui.mount({ ...ROW, surface: 'terminal', props: { ...ROW.props, tool_use_id: w.id() } })
  expect((await ui.find({ type: 'Text', text: /^harness / }))?.text).toBe(`harness ${TASK} · 1:51`)
  await ui.unmount()
  await w.clock.advance(5000)
  await call
})

test("a rerun of a task does not show the task's earlier result", async ($, on) => {
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 900 },
    [VIEW]: { ...finished, started: 700 }, // ended at 830 s, before this call
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(3000)
  const ui = await $.ui.mount({ ...ROW, surface: 'desktop', props: { ...ROW.props, tool_use_id: w.id() } })
  expect(await ui.find({ type: 'Text', text: /^harness / })).toBeUndefined()
  await ui.unmount()
  expect(w.statuses.every(status => status === undefined)).toBe(true)
  await w.clock.advance(3000)
  await call
})

test('a stale note from an earlier run is not shown for a run with no task id', async ($, on) => {
  const w = world(on, {
    [`${LIVE}/latest.json`]: { task: TASK, view: VIEW, at: 900 }, // 100 s before the call
    [VIEW]: running,
  })
  const call = $.tool.call({ tool: 'Bash', command: 'harness run --spec-file - <<EOF' })
  await w.clock.advance(1000)
  const ui = await $.ui.mount({ ...ROW, surface: 'desktop', props: { ...ROW.props, tool_use_id: w.id() } })
  expect(await ui.find({ type: 'Text', text: /^harness / })).toBeUndefined()
  await ui.unmount()
  await w.clock.advance(5000)
  await call
})

test('the card shows the task summary and the change in one line when present', async ($, on) => {
  const DIAGRAM = '/repo/.git/myharness/tasks/t20261208-110821-1761c2/progress.diagram.json'
  const SPEC = '/repo/.git/myharness/tasks/t20261208-110821-1761c2/spec.md'
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: { ...running, meta: { writer_model: 'opus', reviewer_model: 'fable' } },
    [SPEC]: 'Cap charge amounts at 100.\n\nClarified with the developer:\nKeep negative values clamped at 0.',
    [DIAGRAM]: { change: { CHANGE: 'cap charge at 100 in charge()' } },
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(1000)
  const ui = await $.ui.mount({ ...ROW, surface: 'terminal', props: { ...ROW.props, tool_use_id: w.id() } })
  expect((await ui.find({ type: 'Text', text: /models:/ }))?.text).toBe('  models: opus → fable')
  expect((await ui.find({ type: 'Text', text: /task:/ }))?.text).toBe('  task: Cap charge amounts at 100.')
  expect((await ui.find({ type: 'Text', text: /plan:/ }))?.text).toContain('cap charge at 100')
  await ui.unmount()
  await w.clock.advance(5000)
  await call
})

const PANE = {
  plugin: 'myharness',
  component: 'Pane',
  requestId: 'harness',
  props: {
    title: 'Harness',
    isFocused: false,
    bodyColumns: 60,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 20 },
    view: {},
  },
} as const

test('a /harness prompt opens the pane at once; a run fills it live and it follows a background run to the result', async ($, on) => {
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: running,
  }
  const w = world(on, files)
  on('prompt.submit', (_, e) => ({ text: e.text }))
  await $.prompt.submit({ text: '/harness fix the rounding bug', wait: false, origin: { kind: 'composer' } })
  expect(w.opened).toEqual(['harness'])
  for (const surface of ['terminal', 'desktop'] as const) {
    const waiting = await $.ui.mount({ ...PANE, surface })
    expect((await waiting.find({ type: 'Text', text: /waiting for the run/ }))?.text).toContain('waiting')
    await waiting.unmount()
  }

  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}`, run_in_background: true })
  await w.clock.advance(6000) // the command has returned; the run has not finished
  await call
  const live = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await live.find({ type: 'Text', text: /^harness / }))?.text).toMatch(`harness ${TASK} · `)
  expect((await live.find({ type: 'Text', text: /→/ }))?.text).toContain('checks and review (fable)')
  await live.unmount()

  files[VIEW] = finished
  await w.clock.advance(2000)
  const done = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await done.find({ type: 'Text', text: /^harness / }))?.text).toBe(
    `harness ${TASK} · 2:10 · APPROVED · 1 round(s) · 2,220 tokens`,
  )
  expect(await done.find({ type: 'Text', text: /→/ })).toBeUndefined()
  await done.unmount()
  expect(w.statuses.at(-1)).toBeUndefined()
  expect(w.opened).toEqual(['harness']) // opened once: a pane the developer closed stays closed
})

test('a prompt that is not a /harness request opens nothing', async ($, on) => {
  const w = world(on, {})
  on('prompt.submit', (_, e) => ({ text: e.text }))
  await $.prompt.submit({ text: 'what does the harness do?', wait: false, origin: { kind: 'composer' } })
  await $.prompt.submit({ text: 'run harness checks', wait: false, origin: { kind: 'composer' } })
  expect(w.opened).toEqual([])
})

test('a harness run started without a /harness prompt opens the pane too', async ($, on) => {
  const w = world(on, {})
  const call = $.tool.call({ tool: 'Bash', command: 'harness run --spec-file -' })
  await w.clock.advance(6000)
  await call
  expect(w.opened).toEqual(['harness'])
})

test('a prompt that could not place a pane retries at launch without blocking the command', async ($, on) => {
  const w = world(on, {}, false)
  on('prompt.submit', (_, e) => ({ text: e.text }))
  await $.prompt.submit({ text: '/harness fix rounding', wait: false, origin: { kind: 'composer' } })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await call
  expect(w.opened).toEqual(['harness', 'harness'])
  expect(w.reads()).toBeGreaterThan(0)
})

test('the model can ask for the pane: the tool opens it and says what the run is doing', async ($, on) => {
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: running,
  })
  on('tool.register', () => ({ value: { tool: 'mcp__myharness__harness_progress' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await call
  const answer = await $.tool.run({ tool: 'mcp__myharness__harness_progress', input: {}, tool_use_id: 'tu-progress' })
  expect(JSON.stringify(answer)).toContain('pane is open')
  expect(w.opened).toContain('harness')
})

test('with no pane to seat, the tool says so and points at harness watch', async ($, on) => {
  const w = world(on, {}, false)
  const answer = await $.tool.run({ tool: 'mcp__myharness__harness_progress', input: {}, tool_use_id: 'tu-progress' })
  expect(JSON.stringify(answer)).toContain('harness watch')
  expect(w.opened).toEqual(['harness']) // asked once; nothing seated it
})

test('the pane has Progress, Diagram and Summary tabs that show the run, its flow and its result', async ($, on) => {
  const DIR = '/repo/.git/myharness/tasks/t20261208-110821-1761c2'
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: { ...finished, plan: ['cap charge at 100', 'clamp negatives'] },
    [`${DIR}/spec.md`]:
      'Cap charge amounts at 100.\n\nClarified with the developer:\nKeep negative values clamped at 0.',
    [`${DIR}/progress.diagram.json`]: {
      change: { CAUSE: 'no cap in charge()', CHANGE: 'cap at 100' },
      nodes: [{ id: 'B', label: 'hosts.py', layer: 'changed', added: 12, removed: 3 }],
    },
    [`${DIR}/result.json`]: {
      status: 'approved',
      rounds: 1,
      size: { added: 12, removed: 3 },
      files: ['hosts.py', 'test_hosts.py'],
      usage: { tokens: 2220 },
      possible_concurrent_files: ['test_hosts.py'],
      open_findings: [{ text: 'a missing test for 0' }],
      removal_candidates: [{ path: 'hosts.py', line: 9, reason: 'dead branch' }],
    },
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await call

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find({ type: 'Button', text: /How it works/ })).toBeDefined()
    expect(await ui.find({ type: 'Button', text: /Summary/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /✓ writer/ })).toBeDefined()

    await ui.press({ key: 'tab-diagram' })
    expect(await ui.find({ type: 'Text', text: /cap at 100/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /✓ writer/ })).toBeUndefined()

    await ui.press({ key: 'tab-summary' })
    expect((await ui.find({ type: 'Text', text: /Cap charge amounts/ }))?.text).toContain('at 100')
    expect((await ui.find({ type: 'Text', text: /Keep negative/ }))?.text).toContain('clamped')
    expect((await ui.find({ type: 'Text', text: /1\. cap charge/ }))?.text).toContain('cap charge at 100')
    expect((await ui.find({ type: 'Text', text: /lines/ }))?.text).toContain('+12/-3 lines · 2 file(s) · 1 round(s) · 2,220 tokens')
    expect((await ui.find({ type: 'Text', text: /Possible concurrent edit/ }))?.text).toContain('test_hosts.py')
    expect((await ui.find({ type: 'Text', text: /finding:/ }))?.text).toContain('a missing test for 0')
    expect((await ui.find({ type: 'Text', text: /removal candidate/ }))?.text).toContain('hosts.py:9')
    await ui.press({ key: 'tab-progress' })
    await ui.unmount()
  }
})

test('the desktop diagram connects the rule to both outcomes and separates supporting details', async ($, on) => {
  const DIR = '/repo/.git/myharness/tasks/t20261208-110821-1761c2'
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: finished,
    [`${DIR}/spec.md`]: 'Cap charge amounts at 100.',
    [`${DIR}/progress.diagram.json`]: {
      change: {
        CAUSE: 'charge() never caps the amount',
        OWNER: 'billing.charge',
        CHANGE: 'cap the amount at 100 inside charge()',
        PLACE: 'billing.py',
      },
      nodes: [
        { id: 'B', label: 'billing.py', layer: 'changed', added: 12, removed: 3, status: 'ok' },
        { id: 'T', label: 'test_billing.py', layer: 'tests', status: 'pass' },
      ],
      edges: [],
    },
    [`${DIR}/result.json`]: {
      status: 'approved',
      rounds: 1,
      size: { added: 12, removed: 3 },
      files: ['billing.py'],
      solution: {
        version: 1,
        round: 1,
        flow: {
          kind: 'branch',
          input: 'Charge <150> & fees',
          rule: 'Cap at 100',
          question: 'How much is charged?',
          changed: 'Amounts over 100 use the cap',
          cases: [
            ['Above 100', 'Pay 100'],
            ['Otherwise', 'Pay the original amount'],
          ],
          refs: ['billing.py:1'],
          same: 'Refunds still work',
        },
        proof: [
          { text: 'Tests pass · pytest tests', tone: 'ok' },
          { text: 'Review: approved', tone: 'ok' },
        ],
      },
    },
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await call

  const desktop = await $.ui.mount({ ...PANE, props: { ...PANE.props, bodyColumns: 90 }, surface: 'desktop' })
  await desktop.press({ key: 'tab-diagram' })
  const picture = async () => (await desktop.find({ type: 'Svg' }))?.props as { source: string; alt: string }
  const before = await picture()
  expect(before.source).toContain('Charge &lt;150&gt; &amp; fees')
  expect(before.source).toContain('Cap at 100')
  expect(before.source).toContain('Pay 100')
  expect(before.source).toContain('Pay the original amount')
  expect(before.alt).toContain('Above 100 → Pay 100')
  expect(await desktop.find({ type: 'Text', text: 'How much is charged?' })).toBeDefined()
  expect(await desktop.find({ type: 'Text', text: /Amounts over 100 use the cap/ })).toBeDefined()
  expect(await desktop.find({ type: 'Text', text: /Refunds still work/ })).toBeDefined()
  expect(await desktop.find({ type: 'Text', text: /billing.py|pytest/ })).toBeUndefined()
  await desktop.press({ key: 'case-1' })
  const after = await picture()
  expect(before.source === after.source).toBe(false)
  expect(after.alt).toContain('Selected: Otherwise')
  expect(await desktop.find({ type: 'Text', text: /Review: approved/ })).toBeDefined()
  await desktop.press({ key: 'details' })
  expect((await picture()).source).toBe(after.source)
  expect(await desktop.find({ type: 'Text', text: /billing.py:1/ })).toBeDefined()
  expect(await desktop.find({ type: 'Text', text: /billing.py \+12/ })).toBeDefined()
  expect(await desktop.find({ type: 'Text', text: /pytest tests/ })).toBeDefined()
  await desktop.press({ key: 'details' })
  expect(await desktop.find({ type: 'Text', text: /billing.py|pytest/ })).toBeUndefined()
  await desktop.unmount()

  const terminal = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await terminal.press({ key: 'tab-diagram' })
  expect(await terminal.find({ type: 'Svg' })).toBeUndefined()
  expect(await terminal.find({ type: 'Text', text: /Cap at 100/ })).toBeDefined()
  expect(await terminal.find({ type: 'Text', text: /Pay the original amount/ })).toBeDefined()
  expect(await terminal.find({ type: 'Text', text: /Tests pass/ })).toBeDefined()
  await terminal.unmount()
})

test('a narrow pane keeps long labels, orders sequence steps and shows states without numbering them', async ($, on) => {
  const diagram = VIEW.replace('progress.view', 'progress.diagram')
  const flow = {
    kind: 'sequence',
    input: 'Save a draft',
    rule: 'Save before publishing',
    before: [['Publish', 'Read an outdated draft']],
    cases: [
      ['Save', 'Store the draft'],
      ['Publish', 'x'.repeat(170) + ' complete'],
    ],
  }
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: running,
    [diagram]: { solution: { version: 1, flow } },
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(1000)
  const ui = await $.ui.mount({ ...PANE, props: { ...PANE.props, bodyColumns: 40 }, surface: 'desktop' })
  await ui.press({ key: 'tab-diagram' })
  const svg = async () => (await ui.find({ type: 'Svg' }))?.props as { source: string; alt: string }
  const steps = (await svg()).source
  expect((await svg()).alt).toContain('Read an outdated draft')
  expect(steps).toContain('Before')
  expect(steps).toContain('After')
  expect(steps).toContain('1. Save')
  expect(steps).toContain('2. Publish')
  expect(steps.replace(/<[^>]+>/g, '')).toContain('x'.repeat(170) + ' complete')
  flow.kind = 'state'
  flow.cases = [
    ['Draft', 'Can edit'],
    ['Published', 'Read only'],
  ]
  await w.clock.advance(2000)
  const states = (await svg()).source
  expect(await ui.find({ type: 'Text', text: /Read an outdated draft/ })).toBeUndefined()
  expect(states).toContain('Can edit')
  expect(states).toContain('Read only')
  expect(states.includes('1. Draft')).toBe(false)
  expect(await ui.find({ type: 'Button', text: /Case 1/ })).toBeUndefined()
  await ui.unmount()
  await w.clock.advance(3000)
  await call
})

test('a final receipt with no flow replaces the old round even at the same commit', async ($, on) => {
  const diagram = VIEW.replace('progress.view', 'progress.diagram')
  const result = VIEW.replace('progress.view.json', 'result.json')
  const identity = { task: TASK, attempt: 'a', revision: 1, commit: 'same' }
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: { ...running, meta: identity, round: 1 },
    [diagram]: {
      ...identity,
      round: 1,
      solution: {
        ...identity, version: 1, round: 1, phase: 'provisional',
        flow: {
          kind: 'branch', input: 'Open shared search', rule: 'Check the filter',
          cases: [['Old case', 'Send the filter']],
        },
      },
    },
  }
  const w = world(on, files)
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(1500)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-diagram' })
  expect(await ui.find({ type: 'Svg' })).toBeDefined()
  files[VIEW] = { ...finished, meta: identity, round: 2 }
  files[result] = {
    ...identity, status: 'approved', rounds: 2,
    solution: { ...identity, version: 1, round: 2, phase: 'complete', fix: 'Rename the filter', flow: null },
  }
  await w.clock.advance(1500)
  expect(await ui.find({ type: 'Text', text: 'Rename the filter' })).toBeDefined()
  expect(await ui.find({ type: 'Svg' })).toBeUndefined()
  await ui.unmount()
  await w.clock.advance(3000)
  await call
})

test('the diagram distinguishes a first draft from a revision and hides the previous explanation', async ($, on) => {
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: { ...finished, final: false, round: 1 },
  }
  const w = world(on, files)
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(3000)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-diagram' })
  expect(await ui.find({ type: 'Text', text: /Waiting for the writer/ })).toBeDefined()
  expect(await ui.find({ type: 'Svg' })).toBeUndefined()
  files[VIEW.replace('progress.view', 'progress.diagram')] = {
    round: 1,
    solution: { version: 1, round: 1, phase: 'live', updates: ['Checkout owns retries.'] },
  }
  await w.clock.advance(1000)
  expect(await ui.find({ type: 'Text', text: /Checkout owns retries/ })).toBeDefined()
  files[VIEW] = { ...finished, final: false, round: 2 }
  files[VIEW.replace('progress.view', 'progress.diagram')] = {
    round: 1,
    change: { CHANGE: 'Old draft' },
  }
  await w.clock.advance(1000)
  expect(await ui.find({ type: 'Text', text: /Waiting for the revised explanation/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Checkout owns retries/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /Old draft/ })).toBeUndefined()
  await ui.press({ key: 'tab-summary' })
  expect(await ui.find({ type: 'Text', text: /^Plan$/ })).toBeUndefined()
  await ui.unmount()
  await w.clock.advance(6000)
  await call
})

test('session history keeps distinct attempts and stays on a saved result while live work advances', async ($, on) => {
  const folder = VIEW.slice(0, VIEW.lastIndexOf('/') + 1)
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: { ...finished, meta: { attempt: 'a', revision: 1 } },
    [folder + 'attempt.md']: 'Limit charges to 100.\n\nClarified with the developer:\nExclude refunds.',
    [folder + 'result.json']: {
      status: 'approved',
      rounds: 1,
      attempt: 'a',
      files: ['billing.py'],
      solution: {
        version: 1,
        attempt: 'a',
        revision: 1,
        round: 1,
        flow: {
          kind: 'branch',
          input: 'Charge 150',
          rule: 'Apply the cap',
          cases: [
            ['Over', 'Pay 100'],
            ['Under', 'Pay the amount'],
          ],
        },
      },
    },
  }
  const w = world(on, files)
  const first = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await first
  const again = $.tool.call({ tool: 'Bash', command: `harness wait ${TASK}` })
  await w.clock.advance(6000)
  await again
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: 'History (1)' })).toBeDefined()

  // This is the same task and directory. Even the request and outcome are replaced.
  files[VIEW] = { ...running, meta: { attempt: 'b', revision: 2 } }
  files[folder + 'attempt.md'] = 'Use the revised limit.'
  delete files[folder + 'result.json']
  const second = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(1500)
  expect(await ui.find({ type: 'Button', text: 'History (2)' })).toBeDefined()
  await ui.press({ key: 'history' })
  expect(await ui.find({ type: 'Text', text: /Limit charges to 100/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Use the revised limit/ })).toBeDefined()
  expect(await ui.find({ type: 'Button', text: /Run 1.*Approved/ })).toBeDefined()
  expect(await ui.find({ type: 'Button', text: /Run 2.*Live/ })).toBeDefined()
  await ui.press({ key: 'run-1' })
  expect(await ui.find({ type: 'Button', text: /Back to live/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /APPROVED/ })).toBeDefined()
  await ui.press({ key: 'tab-diagram' })
  expect((await ui.find({ type: 'Svg' }))?.props?.alt).toContain('Apply the cap')
  await ui.press({ key: 'tab-summary' })
  expect(await ui.find({ type: 'Text', text: /Exclude refunds/ })).toBeDefined()
  await w.clock.advance(2000)
  expect(w.statuses.at(-1)).toMatch(/checks and review/)
  const row = await $.ui.mount({ ...ROW, surface: 'desktop', props: { ...ROW.props, tool_use_id: w.id() } })
  expect(await row.find({ type: 'Text', text: /Use the revised limit/ })).toBeDefined()
  await row.unmount()
  files[VIEW] = { ...finished, head: 'STOPPED: test failure', meta: { attempt: 'b', revision: 2 } }
  files[folder + 'result.json'] = { status: 'stopped', attempt: 'b', rounds: 2 }
  await w.clock.advance(3000)
  await second
  expect(await ui.find({ type: 'Text', text: /Exclude refunds/ })).toBeDefined()
  expect(await ui.find({ type: 'Button', text: /Latest run/ })).toBeDefined()
  await ui.press({ key: 'latest' })
  expect(await ui.find({ type: 'Text', text: /Use the revised limit/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /STOPPED/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Exclude refunds/ })).toBeUndefined()
  await ui.unmount()
})

test('the terminal picker works while waiting for a new prompt and never searches other conversations', async ($, on) => {
  const other = 't20261208-120000-abcdef'
  const otherView = VIEW.replace(TASK, other)
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: finished,
    [VIEW.replace('progress.view.json', 'spec.md')]: 'Original task',
    [`${LIVE}/latest.json`]: { task: other, view: otherView, at: 1005 },
    [otherView]: { ...finished, task: other },
    [otherView.replace('progress.view.json', 'spec.md')]: 'Other conversation',
  }
  const w = world(on, files)
  on('prompt.submit', (_, e) => ({ text: e.text }))
  const first = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await first
  await $.prompt.submit({ text: '/harness a new request', wait: false, origin: { kind: 'composer' } })
  const before = w.reads()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /waiting for the run/ })).toBeDefined()
  await ui.press({ key: 'history' })
  expect(await ui.find({ type: 'Text', text: /Other conversation/ })).toBeUndefined()
  await ui.press({ key: 'run-1' })
  expect(await ui.find({ type: 'Text', text: /Original task/ })).toBeDefined()
  await ui.unmount()
  const reopened = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await reopened.find({ type: 'Text', text: /Original task/ })).toBeDefined()
  await reopened.press({ key: 'latest' })
  expect(await reopened.find({ type: 'Text', text: /waiting for the run/ })).toBeDefined()
  expect(w.reads()).toBe(before)
  await reopened.unmount()
})

test('the progress tool answers with a string, the shape a registered tool may return (#339)', async ($, on) => {
  world(on, {})
  const answer = (await $.tool.run({
    tool: 'mcp__myharness__harness_progress',
    input: {},
    tool_use_id: 'tu-progress',
  })) as { result?: unknown }
  expect(typeof answer.result).toBe('string')
})

test('a fast retry ignores the just-finished attempt until new files arrive', async ($, on) => {
  const receipt = VIEW.replace('progress.view', 'result')
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: { ...finished, started: 875, head: 'STOPPED', meta: { attempt: 'a' } },
    [receipt]: { attempt: 'a', status: 'stopped' },
  }
  const w = world(on, files)
  const first = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await first
  const retry = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(1500)
  files[VIEW] = { ...running, started: 1007, meta: { attempt: 'b' } }
  delete files[receipt]
  await w.clock.advance(1500)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: 'History (2)' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /checks and review/ })).toBeDefined()
  await ui.unmount()
  await w.clock.advance(3000)
  await retry
})

test('history pages across tasks and can return from the oldest run', async ($, on) => {
  const files: Record<string, unknown> = {}
  const w = world(on, files)
  for (let n = 1; n <= 6; n++) {
    const task = TASK.slice(0, -1) + n
    const path = VIEW.replace(TASK, task)
    files[`${LIVE}/${task}.json`] = { task, view: path, at: 1000 + n * 6 }
    files[path] = { ...finished, task, started: 1000 + n * 6 - finished.t }
    files[path.replace('progress.view.json', 'spec.md')] = 'Request ' + n
    const call = $.tool.call({ tool: 'Bash', command: `harness run ${task}` })
    await w.clock.advance(6000)
    await call
  }
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'history' })
  expect(await ui.find({ type: 'Text', text: 'Request 6' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: 'Request 1' })).toBeUndefined()
  await ui.press({ key: 'older' })
  expect(await ui.find({ type: 'Text', text: 'Request 1' })).toBeDefined()
  await ui.press({ key: 'newer' })
  await ui.press({ key: 'older' })
  await ui.press({ key: 'run-1' })
  expect(await ui.find({ type: 'Text', text: /Request 1/ })).toBeDefined()
  await ui.press({ key: 'latest' })
  expect(await ui.find({ type: 'Text', text: /Request 6/ })).toBeDefined()
  await ui.unmount()
})

test('the compact widget can open history before the first run', async ($, on) => {
  world(on, {})
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop', props: { ...PANE.props, placement: 'widget' } })
  expect(await ui.find({ type: 'Button', text: 'History (0)' })).toBeDefined()
  await ui.press({ key: 'history' })
  expect(await ui.find({ type: 'Text', text: /No recorded runs/ })).toBeDefined()
  await ui.press({ key: 'history' })
  expect(await ui.find({ type: 'Text', text: /waiting for the run/ })).toBeDefined()
  await ui.unmount()
})

test('the inline card can reopen a closed pane directly on this chat’s history', async ($, on) => {
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: finished,
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(6000)
  await call
  const row = await $.ui.mount({ ...ROW, surface: 'desktop', props: { ...ROW.props, tool_use_id: w.id() } })
  await row.press({ key: 'open-history' })
  expect(w.opened).toEqual(['harness', 'harness'])
  const pane = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await pane.find({ type: 'Text', text: 'This session · 1 run' })).toBeDefined()
  await pane.unmount()
  await row.unmount()
})

test('a stale diagram does not hide a stopped result and a wrong revision cannot finish it', async ($, on) => {
  const folder = VIEW.slice(0, VIEW.lastIndexOf('/') + 1)
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: { ...finished, head: 'STOPPED', meta: { attempt: 'a', revision: 2 } },
    [folder + 'result.json']: { status: 'approved', attempt: 'a', revision: 1 },
    [folder + 'progress.diagram.json']: {
      solution: { attempt: 'a', revision: 1 },
      change: { CHANGE: 'stale' },
    },
  }
  const w = world(on, files)
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(1500)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /waiting for the matching result/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /APPROVED/ })).toBeUndefined()
  files[folder + 'result.json'] = { status: 'stopped', attempt: 'a', revision: 2 }
  await w.clock.advance(1500)
  expect(await ui.find({ type: 'Text', text: /STOPPED/ })).toBeDefined()
  await ui.press({ key: 'tab-diagram' })
  expect(await ui.find({ type: 'Text', text: /stale/ })).toBeUndefined()
  await ui.unmount()
  await w.clock.advance(3000)
  await call
})

test('a permanently missing result stops polling without displaying approval', async ($, on) => {
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: { ...finished, meta: { attempt: 'missing', revision: 1 } },
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(20000)
  await call
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /Matching result unavailable/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /APPROVED/ })).toBeUndefined()
  const before = w.reads()
  await w.clock.advance(6000)
  expect(w.reads()).toBe(before)
  await ui.unmount()
})

test('a fresh pane recovers previous attempts from a named run, including a literal shell binding', async ($, on) => {
  const prior = 't20261208-100000-abcdef'
  const scope = 'd'.repeat(64)
  const attempt = 'e'.repeat(32)
  const dir = '/repo/.git/myharness/history/' + scope
  const files: Record<string, unknown> = {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 1000 },
    [VIEW]: { ...running, meta: { attempt: 'a'.repeat(32), revision: 1 } },
    [VIEW.replace('progress.view', 'scope')]: JSON.stringify(scope),
    [dir + '/index.json']: [
      { attempt, task: prior, title: 'Earlier limit', status: 'approved', revision: 1, elapsed: 75 },
      { attempt: '../untrusted', task: prior, title: 'Invalid entry' },
    ],
    [dir + '/' + attempt + '.json']: {
      task: prior,
      final: true,
      elapsed: 75,
      done: ['Prior step'],
      rest: [],
      status: 'approved',
      head: 'APPROVED',
      meta: { attempt, revision: 1 },
      spec: 'Earlier limit',
      summary: {
        attempt,
        tokens: 321,
        status: 'approved',
        solution: { version: 1, attempt, revision: 1, fix: 'Allow at most 50' },
      },
    },
  }
  const w = world(on, files)
  const call = $.tool.call({ tool: 'Bash', command: `task='${TASK}'; harness run "$task"` })
  await w.clock.advance(1500)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop', props: { ...PANE.props, placement: 'widget' } })
  expect(await ui.find({ type: 'Button', text: 'History (2)' })).toBeDefined()
  await ui.press({ key: 'history' })
  expect(await ui.find({ type: 'Text', text: 'Earlier limit' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Invalid entry/ })).toBeUndefined()
  await ui.press({ key: 'run-1' })
  expect(await ui.find({ type: 'Text', text: /Prior step/ })).toBeDefined()
  await ui.press({ key: 'tab-summary' })
  expect(await ui.find({ type: 'Text', text: /321 tokens/ })).toBeDefined()
  await ui.press({ key: 'tab-diagram' })
  expect(await ui.find({ type: 'Text', text: 'Allow at most 50' })).toBeDefined()
  await ui.press({ key: 'latest' })
  expect(await ui.find({ type: 'Text', text: /checks and review/ })).toBeDefined()
  await ui.unmount()
  await w.clock.advance(4500)
  await call
})
