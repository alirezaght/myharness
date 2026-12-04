---
name: work
description: Route accepted work directly to the active writer or prepare a STANDARD or COMPLEX task on the host. Use for native implementation without an orchestrator.
---
# Native implementation

Preserve existing work and honor the user's scope and repository instructions. Native work does not issue protected AL approval. Use the named route when supplied. For a known local implementation path with clear acceptance, choose SMALL. Use STANDARD for ordinary feature work that needs a plan. Use COMPLEX for a new algorithm, invariant or protocol.

Use SMALL when the implementation path is known and all acceptance checks belong to one local change. Choose STANDARD when the work needs a plan across components or consumers. Honor an explicitly named route.

**SMALL** — Implement in this session. Read the spec and affected files together when possible. Check boundaries implied by the public input domain, including valid values beyond runtime conversion limits. Run the relevant tests.

**STANDARD and COMPLEX** — From the target checkout, run `python3 <skill-directory>/../../scripts/prepare_task.py --route ROUTE --spec FILE`. For COMPLEX add `--hard-part "the invariant, protocol or algorithm"`. Pass the accepted file directly. If supplied as text, save it verbatim to a temporary file outside the checkout. The command returns the starting revision, tracked path sample, packet path and short specs inline. Read the packet for longer specs. Combine preparation and known source reads in the first tool call. Use that result for the implementation and any handoff.

For STANDARD, identify the owner and affected consumers, then implement the change and a distinguishing regression. For unbounded inputs, exercise the public conversion path past its runtime limit and assert the exact result against an independent expectation.

For COMPLEX, state the invariant and a counterexample. Check ordering, concurrency boundaries, ownership, isolation and failure cases through the public interface. Treat operations that traverse growing collections as scaling-sensitive even when both designs are linear. Compare two viable hot-path designs on identical growing inputs. Group the timing checks into one experiment. Prefer a representation that makes the invariant structural. Preserve validation and independent copies while avoiding repeated traversal. Interleave measurements across equal, overlapping and disjoint inputs. Keep timing experiments outside the regression suite unless the task calls for a stable performance gate.

Use one verification pass for the final candidate when it answers the acceptance criteria. With Python, suppress disposable bytecode during checks. Honor required reviews. Report the result, measurements and outstanding review briefly. For service changes requiring host verification and fresh independent review, use LIGHT.
