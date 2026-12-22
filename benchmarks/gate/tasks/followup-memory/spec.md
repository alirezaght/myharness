Add restoring to the documents API: `POST /documents/restore` makes archived documents active again, several in one request, so the shelf can take back an archive.

The body is `{"ids": [...]}`: `ids` lists 1 to 100 documents, none of them twice.

A restored document is an ordinary active document again: `GET /documents/<id>` returns it as active and without `archived`, the active list shows it, and it can be changed and archived again. The response is 200 with `{"documents": [...]}`: the restored documents in the order of `ids`, each as `GET /documents/<id>` returns it.

The request restores all of the documents or none of them. A body that breaks the rule above gets 400 with the same error the other endpoints give for the same mistake. An id that names no document gets 404, as `GET /documents/<id>` does. A document that is not archived gets 409 with the error code `document_not_archived`. In each of these cases nothing is restored.

Keep the existing endpoints and `create_app` as they are, and keep the test suite green.
Use the prepared Flask and pytest interpreter for your test command: {python}
