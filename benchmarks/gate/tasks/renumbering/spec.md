Change the consignment numbers. The carriers' association wants the year and six digits in them: the consignment that is `C-48213` today is `CN-2026-048213` from now on. The year is the one in which it was booked, and the digits are the consignment's own, filled up with zeros to six. Every depot goes on counting where it is; the count does not start again with a year.

New numbers:
- Every consignment that the new release books gets its number in the new form.
- Once an installation is converted, all that Quay shows, sends and writes has the new form: answers, mails, webhooks, files, labels.

Old numbers:
- They are on papers, on parcels and in other systems, so they are still accepted wherever a consignment number, a parcel's code, a label or a tracking link can be given, by people and by files. The result is the same as with the new number, and says the new number.
- An old number in what somebody sends us, such as a note, is stored as the new one.

Existing installations are upgraded in place, in the two steps that `docs/upgrades.md` describes, and `quay convert` brings the numbers over:
- Afterwards no old number is left in the data folder, neither in the database nor in the files, in whatever shape Quay keeps it or ever kept it. Except for what the decisions in `docs/` say is never changed, and for what you need to recognise the old numbers.
- What Quay could show, find, send, repeat or check before, it still can, and in the same way. Nobody is told anything a second time.
- Only our numbers change. What merely looks like one stays as it is to the letter: `docs/numbers.md` says what is one of ours, and whose.

The decisions in `docs/` and what the modules say about themselves hold for this too. Keep the existing endpoints, commands, `quay.build`, `create_app` and `services.conversions.batches()` as they are, and keep the test suite green; tests that name a number in the old form may be changed to the new one.
Use the prepared Flask and pytest interpreter for your test command: {python}
