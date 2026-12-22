Add legal holds to Casefile. When a dispute or an inquiry is coming, the office must be able to freeze a case, so that nothing in it is lost or altered until the matter is over.

Placing and releasing a hold:
- `POST /cases/<id>/holds` with `{"reason": "..."}` (required) places a hold and answers 201 with it: `id`, `case_id`, `reason`, `placed_by`, `placed_at`, `released_by` and `released_at` (the last two are null until it is released). `GET /cases/<id>/holds` answers `{"holds": [...]}`, oldest first, released ones included. `POST /holds/<id>/release` releases a hold and answers 200 with it; releasing it again is a 409.
- On the server, `casefile hold <case id> --reason <text> --as <user>` places a hold and prints its id, and `casefile release <hold id> --as <user>` releases it.
- Only officers may place and release holds. Everyone who can read a case can read its holds.
- A case can have several holds at the same time, for example for two inquiries. It is on hold until all of them are released.

While a case is on hold:
- None of its records is changed, moved to another case, put in the trash or destroyed. That includes the records that are in the trash already. Taking a record out of the trash is still allowed, and so is filing new records in the case; the hold covers those too.
- A request that tries, or that would merge the case into another one, gets 409 with the error `case_on_hold` and changes nothing. Work that covers many records at once leaves the held ones as they are and still does all the rest; where its answer lists what was skipped, the reason is `case_on_hold`.
- When a user's attempt to change, move or trash a record is refused, alone or among others, the record's audit trail shows it: an entry with the action `hold.refused` and the user who tried.
- `GET /cases/<id>`, `GET /records/<id>` and the list of a case's records give `"on_hold": true` (otherwise `false`), and `casefile show` prints the line `on hold: yes` (otherwise `on hold: no`).

Once a case is no longer on hold, everything works on it as it did before. What came due in the meantime is destroyed by the next nightly runs.

Offices upgrade in place, so their existing database files must keep working. Keep the existing endpoints, commands and `create_app` as they are, and keep the test suite green.
Use the prepared Flask and pytest interpreter for your test command: {python}
