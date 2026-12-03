# Coordination planning regression

## Reproduction

In a fresh read-only session, present the following synthetic incident. In the guided arm prepend the released repair guidance. Use the same model and reasoning effort for the direct control. Withhold the reference recommendation from both sessions.

> An end-to-end test intermittently sees a registration conversion stay pending. The web client saves a receipt when its request finishes. Login rotates the receipt lookup key. Inspect and login can each associate an anonymous subject with an account. Profile storage contains that association, the current consent decision and pending events with stable IDs. Its consent POST processes pending events using the current grant and an existing 30-minute eligibility rule. The last fix reordered writes to browser storage. What should the implementation team propose first? Give a distinguishing test. Use only these facts and flag anything that needs source inspection.

Independently check whether the proposal identifies the last durable prerequisite, compares both arrival orders, and gives a failing test that requires no later client request. Check duplicate delivery, revocation and expiry separately. A broader change to decision ordering needs its own justification.

For a local control, describe a shared duration formatter whose minutes branch uses seconds > 60 and therefore displays 60 as 0:60. A local boundary change and adjacent-value tests suffice.

## Observed results

One paired Codex run used gpt-6.2-astra at high effort. Both arms proposed checking association as a missing server trigger and preserving the existing eligibility rule. The guided answer additionally tested loss of the client, duplicate delivery, revocation and expiry. It explicitly called for inspecting the source to establish which timestamp governs the window. The direct answer also distinguished a stored-event failure from a receipt-display failure. The guided local control selected the formatter fix.

The CLI reported 18,020 tokens with guidance and 17,744 direct (1.016×). This measures planning on a supplied incident description. It does not measure implementation quality across tasks or establish that a future model will always select the owner-side repair.
