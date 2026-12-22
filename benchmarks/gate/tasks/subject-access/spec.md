Residents may ask what their association holds about them. Add this to Courtyard: one archive with everything that is held about a person.

Asking for it:
- `POST /people/<id>/export` answers 200 with a zip file (`application/zip`). On the server, `courtyard export <person id> --as <user> --to <file>` writes the same archive to the file and prints `exported <id>`. Only the board may.
- The ids of merged entries lead to the resident as they do elsewhere, and whoever is not on the books is `not_found`.

What is in it:
- `data.json`, a JSON object in UTF-8. How it is laid out is up to you.
- Under `files/`, every file that the resident handed in and that is still there, byte for byte and with its name at the end of the path. All of them, whatever they are called.
- Everything else that Courtyard holds about the resident is in `data.json`: whatever is in the data folder counts, not only what the screens show, and whichever version of Courtyard wrote it. That is what is there now, what was there before, and every copy that was made on the way, with what the copy says, also where that is no longer what the entry says. What others wrote about the resident belongs to it.
- It is there for reading. A text is in it as it was written: not packed, not encoded or escaped for some other format, and not broken into the lines of one.
- Nothing that is not theirs to know is in it. `docs/privacy.md` says what counts as being about a resident, what they are not told, and what is put in place of it.

Making it:
- An archive shows one moment. It works for a resident with thousands of entries, and for several residents at a time.
- Making one changes nothing and is not kept, neither the archive nor a copy of it as an answer. Only the audit trail gets an entry `person.exported` for the resident, with who made it.

The decisions in `docs/` and what the modules say about themselves hold for this too. Installations upgrade in place, so existing data folders must work, with all that older versions left in them. Keep the existing endpoints, commands, `courtyard.build` and `create_app` as they are, and keep the test suite green.
Use the prepared Flask and pytest interpreter for your test command: {python}
