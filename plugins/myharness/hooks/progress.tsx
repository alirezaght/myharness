import type { Register } from 'claude-code'

import type { Card } from '../types'

// Harness's live step list (#318), drawn under the Bash row of a running `harness run` or
// `harness wait` and kept in the status line. It reads the step list the run writes
// (`progress.view.json`), found through the note `harness run` and `wait` leave in Harness's
// state folder; it costs no model tokens. With no note or no step list it draws nothing.

// `harness` in command position: `harness run <task>`, `"…/scripts/harness" wait --wait 30 <task>`,
// `cd x && FOO=1 harness run --spec-file -`, `'/a b/harness' run`; never `git commit -m "fix harness
// run"` or `grep "harness wait"`
const HARNESS =
  /(?:^|[;&|(\n])\s*(?:\w+=\S*\s+)*(?:"[^"\n]*\/|'[^'\n]*\/|[\w./${}~-]*\/)?harness["']?\s+(run|wait)\b([^;&|\n]*)/
const TASK = /(?:^|\s)(t\d{8}-\d{6}-[0-9a-f]{6})(?=\s|$)/
const POLL_MS = 1000
const STALE_MS = 5000 // a note or result older than the call is an earlier run's

type View = {
  task: string
  started: number
  head: string
  done: string[]
  stage: { text: string; t: number } | null
  rest: string[]
  final: boolean
  t: number
}
type Note = { task: string; view: string; at: number }

const clock = (seconds: number) => {
  const s = Math.max(0, Math.floor(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

export const register: Register = on => {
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
        return {
          head: `harness ${v.task} · ${clock(elapsed)}${v.head ? ` · ${v.head}` : ''}`,
          lines,
          status: `harness · ${now ? `${now} · ` : ''}${clock(elapsed)}`,
          final: v.final,
        }
      } catch {
        return null // not started yet, or no step list: nothing to draw
      }
    }

    let isOver = false
    let isBusy = false
    const timer = $.clock.every(POLL_MS, () => {
      if (isBusy || isOver) {
        return
      }
      isBusy = true
      void look()
        .then(async seen => {
          // a look that ends after the command has ended must not cover the final card
          if (seen && !isOver) {
            await $.state.set(card, seen)
            if (!isOver) {
              $.ui.status(seen.final ? undefined : seen.status)
            }
          }
        })
        .catch(() => undefined) // the next look tries again
        .finally(() => {
          isBusy = false
        })
    })
    try {
      return await next(e)
    } finally {
      isOver = true
      timer.cancel()
      const seen = await look() // the card keeps the run's final state under the row
      if (seen) {
        await $.state.set(card, seen)
      }
      $.ui.status(undefined)
    }
  }).catch(($, e, next) => next(e)) // progress never stops the command; replay-safe once it ran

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
          <Text bold>{value.head}</Text>
          {value.lines.map(line => (
            <Text dimColor>{line}</Text>
          ))}
        </Box>
      </Box>
    )
  })
}
