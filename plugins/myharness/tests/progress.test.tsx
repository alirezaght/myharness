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

test('the card shows the live logical diagram, task summary, and plan when present', async ($, on) => {
  const DIAGRAM = '/repo/.git/myharness/tasks/t20261208-110821-1761c2/progress.diagram.json'
  const SPEC = '/repo/.git/myharness/tasks/t20261208-110821-1761c2/spec.md'
  const w = world(on, {
    [`${LIVE}/${TASK}.json`]: { task: TASK, view: VIEW, at: 999 },
    [VIEW]: { ...running, meta: { writer_model: 'opus', reviewer_model: 'fable' } },
    [SPEC]: 'Cap charge amounts at 100.\n\nClarified with the developer:\nKeep negative values clamped at 0.',
    [DIAGRAM]: {
      ascii: [
        'callers(cli.py) ──▶ [★hosts.py (+12/-3)]',
        'tests: test_hosts.py ✓',
        'plan: cap charge at 100 in charge()',
      ],
    },
  })
  const call = $.tool.call({ tool: 'Bash', command: `harness run ${TASK}` })
  await w.clock.advance(1000)
  const ui = await $.ui.mount({ ...ROW, surface: 'terminal', props: { ...ROW.props, tool_use_id: w.id() } })
  expect((await ui.find({ type: 'Text', text: /models:/ }))?.text).toBe('  models: opus → fable')
  expect((await ui.find({ type: 'Text', text: /task:/ }))?.text).toBe('  task: Cap charge amounts at 100.')
  expect((await ui.find({ type: 'Text', text: /callers\(cli\.py\)/ }))?.text).toContain('★hosts.py')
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
  await $.prompt.submit({ text: '/harness fix the rounding bug' })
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
  await $.prompt.submit({ text: 'what does the harness do?' })
  await $.prompt.submit({ text: 'run harness checks' })
  expect(w.opened).toEqual([])
})

test('a harness run started without a /harness prompt opens the pane too', async ($, on) => {
  const w = world(on, {})
  const call = $.tool.call({ tool: 'Bash', command: 'harness run --spec-file -' })
  await w.clock.advance(6000)
  await call
  expect(w.opened).toEqual(['harness'])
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
  const answer = await $.tool.run({ tool: 'mcp__myharness__harness_progress', input: {} })
  expect(JSON.stringify(answer)).toContain('pane is open')
  expect(w.opened).toContain('harness')
})

test('with no pane to seat, the tool says so and points at harness watch', async ($, on) => {
  const w = world(on, {}, false)
  const answer = await $.tool.run({ tool: 'mcp__myharness__harness_progress', input: {} })
  expect(JSON.stringify(answer)).toContain('harness watch')
  expect(w.opened).toEqual(['harness']) // asked once; nothing seated it
})
