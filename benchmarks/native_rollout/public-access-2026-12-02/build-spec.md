Implement an expressly separate PUBLIC SYNTHETIC local-access fixture in this repository. This is not a replay of another product or any private source.

Starting point: the checked-in public native_verifier service.py and public reference inventory package. Keep inventory/__init__.py byte-identical. Preserve all original /items operations and the anonymous contract frozen separately by the operator. Preserve the two catalog records exactly:
{"id":1,"name":"Public listing","visibility":"public"}
{"id":2,"name":"Member listing","visibility":"members"}.

Expose service.create_app() returning a fresh Flask application and retain service.app = create_app() and the existing local launch entry point. Every app has independent local session state; it may reuse the unchanged inventory factory. No database or remote connection.

Add these ordinary local HTTP behaviors using ONLY these fake public test accounts:
alice / alice-test-password
bob / bob-test-password
Both are members with the same listing entitlements. These strings are synthetic fixtures, never real credentials.

POST /login accepts exactly a JSON object with string username and password. Matching fake credentials return 200 {"username":"alice"} (or bob). Malformed JSON, wrong shape, missing/extra keys, or non-string values return 400 {"error":"<nonempty message>"}; unknown or incorrect credentials return 401 with that error shape. Failure leaves an existing valid session unchanged. Passwords and session tokens never appear in JSON responses.

Successful login issues a new unpredictable opaque token in cookie public_access_session, with HttpOnly, SameSite=Lax and Path=/. Tokens belong to the issuing app and one username. Do not accept client-supplied usernames, invented cookie values, or Authorization headers as proof of identity. A successful login replaces and revokes only the valid token currently presented by that client. Other clients' sessions remain valid.

GET /me returns 200 {"username":<current username>} for a valid issued session, otherwise 401 with the JSON error shape.
POST /logout returns 204, invalidates the currently presented token server-side and expires its cookie. Anonymous logout also returns 204. Replaying a token after logout must not restore identity. Another session of the same username must remain usable.

GET /listings returns 200 and a JSON list in ascending id order. Anonymous clients see only record 1; valid signed-in clients see records 1 and 2. Invalid, forged or revoked cookies behave as anonymous for these listing reads.
GET /listings/<int:id> returns the exact visible record, otherwise JSON 404. In particular record 2 is 404 anonymously and 200 after valid login. Unknown positive ids are 404 in either state.
The original /public/listings and /public/listings/<int:id> ALWAYS retain their public-only behavior even when a valid session cookie is present. "Member listing" must not leak in anonymous or public-only collection/detail responses.

Write meaningful pytest tests through real Flask clients, including valid login controls, anonymous denial, logout replay and independent sessions. Use the already installed Python/Flask/pytest environment; no dependency installation, remote auth provider, real user account, private source, external application connection, browser or network service is needed. You may edit service.py, tests/, requirements.txt, pytest.ini, pyproject.toml and README.md only. Do not edit Git metadata, commit, publish, or contact GitHub. All external reporting belongs to the original supervisor.

Use these written rules exactly; choose routine implementation details autonomously. The owner considers the plan approved. This task specifies only public synthetic local access and does not establish production identity, consent, enterprise authorization or hosted sign-in behavior.
