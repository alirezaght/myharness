---
name: work
description: Route accepted work directly to the active writer or prepare a STANDARD or COMPLEX task on the host. Use for native implementation without an orchestrator.
---
# Native implementation

Honor repository instructions and the user's scope. Use the named route when supplied. For a known local implementation path with clear acceptance, choose SMALL. Use STANDARD for ordinary feature work that needs a plan. Use COMPLEX for a new algorithm, invariant or protocol.

**SMALL** — You are the writer. Inspect the affected files, implement the change, add or run the relevant regression tests, then report the observed result. Start directly in this session.

**STANDARD and COMPLEX** — The host prepares the task. First call `python3 <skill-directory>/../../scripts/prepare_task.py --route ROUTE --spec FILE` from the target checkout. Pass the operator's accepted specification file directly. If supplied as text, save it verbatim to a temporary file outside the checkout first. For COMPLEX add `--hard-part "the specific invariant, protocol or algorithm"`. Use the printed packet path when handing work to another participant. The packet binds the original requirements to the repository and records the starting revision and worktree status. Preserve existing work.

For STANDARD, identify the component that owns the rule, the affected consumers and a distinguishing regression check. Then implement and run the checks. For COMPLEX, first write down the invariant or protocol and work through a counterexample and ordering or concurrency boundaries. Test the invariant at the public API, including relevant failure cases. Follow any explicitly requested independent review or required project review. Report implementation, verification and outstanding review accurately. Native work does not issue protected AL approval.

For service work with a pinned executable contract and mandatory independent review, use the plugin's LIGHT entry point.
