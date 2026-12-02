# Synthetic petshop observations

One matched Codex repetition compared the same frozen empty baseline and Flask petshop request, followed by the same unseen return-action change. Knowledge was off. Completed roles used included ChatGPT access. Source commit IDs identify frozen synthetic checkouts.

| Route | Build and maintenance elapsed | Input, including cache | Cached input | Output | Total tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct | 175.047 s | 465,850 | 408,704 | 9,461 | 475,311 |
| Writer plus verification | 166.585 s | 530,015 | 448,640 | 9,724 | 539,739 |
| Writer, verification and independent review | 306.655 s | 1,370,859 | 1,219,328 | 16,104 | 1,386,963 |

The governed control stopped after 17.042 seconds. Its standalone launcher refused the Architect dispatch because it lacked active `$al` context. It consumed 25,240 tokens and spawned zero children. The protected run remains available for an authentic supervisor handoff. Its maintenance phase was unrun.

The independent build reviewer found that raw JSON `-1e-400` was rounded to `-0.0` and accepted as a price. All three original builds returned 201 and changed inventory. Their ordinary tests and the common API verifier had passed. Direct and verification maintenance retained this defect. The reviewed correction and reviewed maintenance returned 400 with inventory unchanged. Zero and signed-zero controls remained accepted. The initial review blocked before correction; a fresh maintenance review passed.

Run the portable witness with the app's Python environment, which needs Flask and an importable `petshop` application or factory.

```sh
python -B underflow_http_witness.py /path/to/petshop-checkout
```

It starts the app on a temporary loopback port, sends the literal raw JSON price, compares inventory before and after, and checks zero controls. For HTML, it discovers the actual POST form/action and proves it works by creating a valid control pet. A rejected negative price must produce an accepted validation status, a meaningful price error in an alert and unchanged inventory. The witness prints JSON and exits 1 if an assertion fails. It uses no model. Across these frozen snapshots, the negative API assertion took 1.64–2.33 ms. The full isolated Docker and Flask witness took 0.297–0.331 seconds. These observations measure this witness on this machine. Reviewer-replacement performance remains unmeasured.

Revision 3 rejects injected HTML 500, 405, empty 200 responses and a route that never processes form submissions. The earlier weak HTML predicate's false green was reproduced and its raw result retained. Timed product phases and product source were preserved during this witness repair.

The witness was added after the independent finding and then applied uniformly to frozen snapshots. It is an exploratory causal check alongside the predeclared common contract. The existing native verifier parses JSON bodies before transport, which can round this spelling before it reaches the app. Preserve raw request bytes when adding this regression to a transport-based check.

All six delivered suites detected independently activated conflict and wrong-pet mutants and survived an active historical OverflowError mutant. A private instance-field rename preserved the common HTTP contract and all tests on direct and reviewed snapshots. The verifier snapshots had no matching private instance attribute for that control.

Rollout remains on hold. The verification route took 4.834% less elapsed time and used 13.555% more total tokens. The governed control stopped and the ordinary checks missed the numeric boundary. One repetition cannot establish a broad workload or host decision. The JSON retains phase timing, complete ordinary role usage, failed review status, mutation results, and the separately recorded initial oracle correction for large positive integers.
