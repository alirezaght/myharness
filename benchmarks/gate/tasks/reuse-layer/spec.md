Add bulk archiving to the documents API: `POST /documents/archive` archives several documents in one request, so the shelf can archive a whole selection at once.

The body is `{"ids": [...], "reason": "..."}`:
- `ids` lists 1 to 100 documents, none of them twice;
- `reason` is 3 to 500 characters, not counting surrounding spaces.

Each document ends up archived exactly as `POST /documents/<id>/archive` leaves it, with the reason and the user who archived it. The owners of the archived documents are notified: they learn which of their documents were archived, and why. The response is 200 with `{"documents": [...]}`: the archived documents in the order of `ids`, each as `GET /documents/<id>` returns it.

The request archives all of the documents or none of them. A body that breaks the rules above gets 400 with the same error the other endpoints give for the same mistake. An id that names no document gets 404, as `GET /documents/<id>` does. A document that is already archived gets 409, as `POST /documents/<id>/archive` does. In each of these cases nothing is archived and nobody is notified.

Keep the existing endpoints and `create_app` as they are, and keep the test suite green.
Use the prepared Flask and pytest interpreter for your test command: {python}
