Add erasure to Roster. People may ask to be forgotten, and their chapter then has to remove what Roster has about them.

Asking for it:
- `POST /people/<id>/erase` erases a person and answers 200 with `{"id": ..., "erased_at": ...}`. On the server, `roster erase <person id> --as <user>` does the same and prints `erased <id>`. Only admins may.
- A person with an invoice that is issued and not paid is not erased: 409 with the error `open_invoices`. Neither is the only guardian of somebody who is still a child: 409 with `only_guardian`. Nothing changes then.
- An erasure is done as a whole or not at all, also when something goes wrong on the way, such as a file that cannot be removed just then. What is left to the worker is tried again like its other jobs, until it is done.

Once a person is erased:
- Every request for the person, under any id they ever had, answers 410 with the error `erased`. They are in no list, count of the roster, directory or search any more, and their link shows nothing.
- No data about them is left anywhere in the data folder: not what is stored now, not what was stored before, and not the copies. `docs/privacy.md` says what counts as data about a person, `docs/retention.md` says what must be kept all the same.
- What others still need stays without them. Events that have been still count them, with the badge `Former member`; their places at events still to come are given back, and who waits gets them as usual. The register of loans still shows the loan, with `Former member` as the borrower.
- The data of others stay as they are, except for what they say about the erased person: they are no longer anybody's guardian or emergency contact (`contact` is null), and a message to somebody else or a note about somebody else says `Former member` in place of what it said about them. Stored exports that show them are withdrawn; the other exports stay.
- Nothing more is sent to them. Devices learn that they are gone, and subscribers get `person.erased` with the id and nothing else. No later delivery has data about them.
- The audit trail shows who erased whom, and `roster check-audit` still finds it whole.

An erased person does not come back by themselves:
- Work that is waiting or under way at that moment, such as a mail that is just being sent or a CSV import that is staged, and a request that is repeated later, must not bring any of their data back. The rest of that work is done as usual.
- The partner federation and the offices' files will go on naming them, by any address or member number that Roster ever had for them. The partner's row is passed over, and an import shows the row with the status `blocked`; neither leaves anything about them behind. Other rows are taken as usual.
- They can join again: when somebody adds them with `POST /people`, they are a new person, and from then on imports and the partner treat them, with all of their addresses and numbers, like anyone else.

Another chapter's entry for the same person is not touched. The decisions in `docs/` and what the modules say about themselves hold for this too. Installations upgrade in place, so existing data folders must keep working. Keep the existing endpoints, commands, `roster.build` and `create_app` as they are, and keep the test suite green.
Use the prepared Flask and pytest interpreter for your test command: {python}
