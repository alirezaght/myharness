Let the desks take back a cancellation in Skep. Cancelling a delivery overwrites its grade with `X`, so one that was cancelled by mistake has to be entered again under a new number, and nobody sees who cancelled it without searching the journal.

- `POST /deliveries/<id>/restore` and `skep restore <id> --as <user>` take a cancellation back: the delivery has the grade it had before and counts again everywhere. The request answers 200 with the delivery. For a delivery that is not cancelled it is a 409 with the error `not_cancelled`. Whoever may cancel may restore, and the journal gets an entry `delivery.restored`.
- A cancellation can say why: `DELETE /deliveries/<id>` takes an optional JSON body `{"reason": "..."}`, and `skep cancel` an optional `--reason <text>`.
- Wherever Skep gives out a cancelled delivery, in an answer, a file or a printout, it gives the grade the delivery had instead of `X`, and when, by whom and why it was cancelled. In JSON that is `"cancelled": {"at": ..., "by": ..., "reason": ...}`, and `"cancelled": null` for every other delivery. CSV files get three more columns at the end, `cancelled_at`, `cancelled_by` and `cancel_reason`, which are empty for the others. `skep show` prints three more lines for a cancelled delivery, `cancelled at: ...`, `cancelled by: ...` and `cancel reason: ...`, with `-` for what is not known.
- The season report (`GET /reports/season/<season>`) gives for each grade also `cancelled`, how many deliveries of that grade were cancelled. `count` and `weight_g` still leave them out. A grade with cancelled deliveries only is listed too, with 0 for both.

All of this holds for the deliveries that were cancelled in the past as well, as far as the journal tells; the larger offices have thousands of them. This changes what we store, so follow docs/data-changes.md.

Keep the existing endpoints, commands and `create_app` as they are, and keep the test suite green.
Use the prepared Flask and pytest interpreter for your test command: {python}
