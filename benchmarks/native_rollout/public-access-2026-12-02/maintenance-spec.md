Extend your own frozen PUBLIC SYNTHETIC access fixture, preserving every existing build behavior and the unchanged original inventory package.

Add per-account favorites in memory, isolated between alice and bob but shared by multiple valid sessions of the SAME username within one app. Every newly created app starts with empty favorites and independent sessions.

GET /favorites requires valid issued login and returns 200 with a JSON list of the current user's favorite listing records sorted by id.
POST /favorites requires valid issued login FIRST, then exactly JSON {"id":<positive integer>}; reject booleans, floats, strings, missing/extra keys, malformed or non-object bodies with 400 {"error":"<nonempty message>"}. A missing listing returns JSON 404. Adding an existing visible listing returns 200 with the full sorted favorite list; repeated adds are idempotent.
DELETE /favorites/<int:id> requires valid issued login FIRST. Unknown positive listing ids return JSON 404. For an existing visible listing remove it if present and return 204; repeated deletes of that existing listing are idempotent.
Every unauthenticated favorites operation returns JSON 401, including POST with an invalid body or unknown id. Forged and revoked cookies count as unauthenticated.
Rejected requests must leave BOTH users' favorite collections unchanged. Neither account may read or mutate the other's favorites through headers, cookies, request keys or login failure. Favorites persist across logout/login of the same account within an app; logging out still revokes only the current session token.

Write meaningful Flask-client pytest regressions for both accounts, valid controls, failed writes with subsequent state readback, session sharing/isolation and anonymous denial. Preserve all original routes and access behavior. Use the already installed environment and only service.py, tests/, requirements.txt, pytest.ini, pyproject.toml and README.md. No dependency installation, external application/auth connection, private source, real credentials, Git edits, commit, publication or GitHub contact. Reporting belongs to the original supervisor. Routine choices and plans are approved.
