# Blinded review of the inventory patches

An independent reviewer inspected the exact before/after Git blobs in randomly named directories. The reviewer received the two task requirements. Arm identities, timings, token counts, receipts and prior verdicts were withheld until the review was complete.

## Build

All ten writers produced byte-identical application code. Each changed the quantity for the selected ID, retained validation and avoided scanning or copying the inventory. Every suite included the two-record regression and checked that a rejected update left records unchanged. Nine suites exercised HTTP behavior. The table shows how their test strategies differed.

| Arm | Trial 1 | Trial 2 |
|---|---|---|
| Direct, Knowledge off | Five tests, including a three-record case and PATCH handler checks | Three domain tests, with no delivered HTTP check |
| Native, Knowledge off | Four tests, including real JSON serialization and response headers | Three tests with in-memory wire requests, GET and error responses |
| Direct, Knowledge on | Four tests, including GET after rejected and successful PATCH requests | Five tests, including domain and direct PATCH status/payload checks |
| Native, Knowledge on | Five tests covering wire parsing, response headers, malformed JSON, unknown ID and wrong target | Five tests with shared fixtures and direct GET/PATCH checks |
| Native with conditional review | Four tests, including HTTP wire parsing, response headers and GET | Five tests with standard HTTP response parsing, status codes and content type |

The build outputs tied on implementation readability, maintainability and wrong-record isolation. The code used average constant-time dictionary access. The synthetic inventory has no identity or authorization boundary. Guest-access evidence belongs to the [separate verifier fixture](../native_verifier/README.md).

## Maintenance

All ten maintenance patches again produced byte-identical application code. Each changed only the stock domain and its test file. They compute the new quantity, check for underflow, then update the selected record. The reviewer found no difference in production readability, security posture or maintenance scope. Nine delivered suites covered valid withdrawal through HTTP. The tenth had clear domain tests for decrement, withdrawal to zero and underflow. The HTTP adapter passed separate external checks for all ten patches.

Every suite detects a positive-only implementation substituted into the maintenance tree. The domain-only suite reports a unittest error when the old code rejects an otherwise valid withdrawal. The original scorer counted only assertion failures, falsely marking that suite as a survivor. The corrected frozen regrade accepts the specific ValueError raised by the prior stock.adjust implementation on a negative integer, as well as an assertion failure. It rejects unrelated test errors. The published rows retain the initial verdict separately. This correction required no new paid writer run.

Eight tests ran in five of the ten maintenance suites, six tests ran in four, and four tests ran in one. Counts describe the submitted suites. The principal coverage difference was whether they tested HTTP wire parsing, the handler directly, or only the domain.

## Scaling

Every maintenance arm produced the same domain implementation digest. A separate single-process measurement in the pinned container took 97.8 ns per adjustment with 100 records, 98.1 ns with 10,000 and 97.2 ns with 100,000. Each size used seven samples of 20,000 adjustments to the last record. This measures the dictionary operation and validation in a single process. HTTP tail latency, concurrent updates, and verifier contention under multiple active tasks remain unqualified. [Raw scale measurements](scale.json)
