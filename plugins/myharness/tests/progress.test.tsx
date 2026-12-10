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

function world(on: On, files: Record<string, unknown>) {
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
  return { clock, statuses, id: () => id, reads: () => reads }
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

test('the card stays with its own run when another run starts meanwhile, and stops looking once over', async ($, on) => {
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
