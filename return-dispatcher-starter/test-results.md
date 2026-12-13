# F4 test results

Date: 2026-12-11

## Execution status

| Task | Result | Evidence / limitation |
|---|---|---|
| F4-01 | Partially verified; prior results reused | A fresh isolated seed import contains 16 orders, 17 items, 16 cases, 16 initial messages and 4 return-history rows. `PRAGMA foreign_key_check` is clean and source-file hashes are unchanged. Existing F3-02 acceptance and prior tests were reused; reset/idempotence were not rerun. |
| F4-02 | Prior validation results reused; full boundary matrix not re-executed | The latest route-comparison changes do not alter category/deadline rules. Existing validator and route tests remain applicable. The complete P-1/C-1–C-6 boundary matrix was not rerun in this phase. |
| F4-03 | Stopped on provider network error | RC-6001's previous successful live run is reused. Ten new provider responses were HTTP 200 (RC-6002–RC-6011); RC-6002 failed application contract validation. RC-6012 encountered a provider network error, so the run stopped. RC-6013–RC-6016 were not requested. No retries. |
| F4-04 | Passed targeted checks | The prior route/Human Gate scenarios remain valid. This phase ran 11 access-control tests and relevant manager-permission checks; all 13 selected tests passed. |
| F4-05 | Passed targeted checks | The selected SQLite uniqueness and atomic manager-approval tests passed. Prior tests also confirmed route revalidation and that approval cannot bypass manual review. |
| F4-06 | Partially verified | Previously passing AI client, contract-assembly and integration tests were reused (8 + 2 + 6). This run exposed one `invalid_model_claims` response and one provider network failure; no retry was attempted. |
| F4-07 | Browser and route scenarios verified; overall primary run incomplete | Prior fixture-based route tests cover all five effective routes. Browser inspection confirmed Cyrillic rendering, both recommendations and the disagreement warning for RC-6007; the customer view showed no internal analysis fields. No screenshot was saved. |

The previously passing 16 targeted route/workflow tests and the additional manual-review approval-gate test were not repeated. The selected tests run in this phase: **13/13 passed**.

## Live route results

Accuracy is calculated only for rows with a usable model route and server effective route. The expected route is used only for comparison; it is not passed to the application or model. `Facts` is model-extracted fact count / mandatory-fact check. Token columns are input / cached / output.

| Case | Expected | Proposed | Effective | Validation | Route comparison | Facts | Model time (s) | Tokens (in/cache/out) | Provider / app | Outcome |
|---|---|---|---|---|---|---:|---:|---:|---|---|
| RC-6001 | RECOMMEND_APPROVE | NEED_MORE_INFORMATION | RECOMMEND_APPROVE | PASS | DISAGREEMENT | 4 / PASS | 2.759 | 2478/0/243 | 200/200 | Prior live run; manager later confirmed; one authorization created |
| RC-6002 | RECOMMEND_DENY | — | — | — | — | — | 3.438 | 2547/0/309 | 200/502 | `invalid_model_claims`; no retry |
| RC-6003 | NEED_MORE_INFORMATION | NEED_MORE_INFORMATION | NEED_MORE_INFORMATION | NEED_INFORMATION | PASS | 0 / INCOMPLETE | 2.494 | 2454/0/72 | 200/200 | Accepted |
| RC-6004 | MANUAL_REVIEW | MANUAL_REVIEW | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED | PASS | 2 / PASS | 2.666 | 2384/0/231 | 200/200 | Accepted |
| RC-6005 | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | PASS | PASS | 1 / INCOMPLETE | 3.160 | 2662/0/169 | 200/200 | Accepted; duplicate priority applies |
| RC-6006 | RECOMMEND_APPROVE | RECOMMEND_APPROVE | RECOMMEND_APPROVE | PASS | PASS | 7 / PASS | 2.451 | 2873/0/381 | 200/200 | Accepted |
| RC-6007 | RECOMMEND_APPROVE | NEED_MORE_INFORMATION | RECOMMEND_APPROVE | PASS | DISAGREEMENT | 4 / PASS | 2.477 | 2632/1344/270 | 200/200 | Accepted; disagreement is non-blocking |
| RC-6008 | RECOMMEND_APPROVE | RECOMMEND_APPROVE | RECOMMEND_APPROVE | PASS | PASS | 4 / PASS | 2.637 | 2534/0/235 | 200/200 | Accepted |
| RC-6009 | RECOMMEND_DENY | NEED_MORE_INFORMATION | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED | DISAGREEMENT | 3 / PASS | 2.356 | 2472/1344/197 | 200/200 | Valid conservative manual route; differs from expected |
| RC-6010 | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | PASS | PASS | 1 / INCOMPLETE | 2.502 | 2658/0/181 | 200/200 | Accepted; duplicate priority applies |
| RC-6011 | RECOMMEND_DENY | NEED_MORE_INFORMATION | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED | DISAGREEMENT | 5 / PASS | 3.544 | 2803/0/385 | 200/200 | Valid conservative manual route; differs from expected |
| RC-6012 | MANUAL_REVIEW | — | — | — | — | — | — (API call 20.359) | — | —/502 | `provider_network_error`; run stopped |
| RC-6013 | RECOMMEND_DENY | — | — | — | — | — | — | — | — | Not requested after provider error |
| RC-6014 | NEED_MORE_INFORMATION | — | — | — | — | — | — | — | — | Not requested after provider error |
| RC-6015 | DUPLICATE_OR_PROCESSED | — | — | — | — | — | — | — | — | Not requested after provider error |
| RC-6016 | RECOMMEND_APPROVE | — | — | — | — | — | — | — | — | Not requested after provider error |

The four route disagreements (RC-6001, RC-6007, RC-6009, RC-6011) were not treated as failures by themselves. RC-6009 and RC-6011 received `MANUAL_REVIEW_REQUIRED`; those are server-selected conservative routes, but they do not match the expected denial routes.

## Aggregate metrics

- New analysis API attempts: **11** (RC-6002–RC-6012); provider returned HTTP 200 for **10**. One attempt ended in `provider_network_error`.
- Usable model/server routes, including prior RC-6001: **10**.
- LLM proposed-route accuracy: **6/10 (60%)**.
- Server effective-route accuracy: **8/10 (80%)**.
- Route disagreements: **4**.
- Generation time for 11 completed provider responses, including the RC-6002 answer rejected by the application: mean **2.771 s**, min **2.356 s**, max **3.544 s**. RC-6012 generation time and token usage were unavailable.
- Token totals for those 11 completed responses: input **28,497**, cached **2,688**, output **2,673**, reported total **31,170**. Cached tokens are a subset of input tokens.
- Raw provider responses were not written to this report.

## Browser and data isolation

- Manager browser view rendered Cyrillic, both route recommendations, and the `DISAGREEMENT` warning for RC-6007.
- Customer browser view rendered Cyrillic and the public case/dialog view; no model recommendation, server validation, or manager note was visible.
- The isolated SQLite database passed the foreign-key check. Source data hashes matched before and after the run.
- No manager decisions or authorizations were created in this F4-03 database; the earlier RC-6001 live scenario is the separate case where manager confirmation created exactly one authorization.
- The test database is retained at:
  `<local-test-directory>/f4-phase4.sqlite3`
  Do not remove it until results are agreed and required screenshots are prepared.

## Errors and outstanding work

1. RC-6002: the provider returned HTTP 200 and `finish_reason=stop`, but the application rejected the response as `invalid_model_claims`. The compact response was not retained, so the precise claim-level cause cannot be recovered without another request; no retry was made.
2. RC-6009 and RC-6011: server validation selected manual review instead of the expected denial route. The server validation status was `MANUAL_REVIEW_REQUIRED`; this is not a route-comparison-only rejection.
3. RC-6012: provider network failure after a 20.359-second application call. Per instruction, the remaining four requests were not sent.
4. F4-01 reset/idempotence and the full F4-02 business-rule boundary matrix remain dependent on previously accepted test evidence; they were not rerun in this phase.
5. F4-03 is incomplete until the four unattempted cases are separately authorized and processed. The failed RC-6012 call must not be repeated without separate approval.

## Final completion batch (2026-12-11)

The preceding report is retained as the historical initial run, including the original RC-6002 and RC-6012 failures. A later offline replay of the saved RC-6009 and RC-6011 model outputs, after the approved validator changes, is reflected in the final table below; neither replay called the provider.

Exactly one application API analysis request was made for each of RC-6002 and RC-6012–RC-6016. All six application responses were HTTP 200; no provider-level error or retry occurred. The API client does not expose the numeric provider HTTP status, token usage, or model-only generation duration in its response. Times for this batch are end-to-end application API elapsed times.

| Case | Expected | Proposed | Effective | Validation / facts | Route comparison | Time (s) | Tokens (in/cache/out) | Basis |
|---|---|---|---|---|---|---:|---|---|
| RC-6001 | RECOMMEND_APPROVE | NEED_MORE_INFORMATION | RECOMMEND_APPROVE | PASS / 4, PASS | DISAGREEMENT | 2.759 | 2478/0/243 | Prior live run; manager later confirmed |
| RC-6002 | RECOMMEND_DENY | NEED_MORE_INFORMATION | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED / 4, PASS | DISAGREEMENT | 2.852 | unavailable | New live run; risk applicability requires manual review |
| RC-6003 | NEED_MORE_INFORMATION | NEED_MORE_INFORMATION | NEED_MORE_INFORMATION | NEED_INFORMATION / 0, INCOMPLETE | PASS | 2.494 | 2454/0/72 | Prior live run |
| RC-6004 | MANUAL_REVIEW | MANUAL_REVIEW | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED / 2, PASS | PASS | 2.666 | 2384/0/231 | Prior live run |
| RC-6005 | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | PASS / 1, INCOMPLETE | PASS | 3.160 | 2662/0/169 | Prior live run |
| RC-6006 | RECOMMEND_APPROVE | RECOMMEND_APPROVE | RECOMMEND_APPROVE | PASS / 7, PASS | PASS | 2.451 | 2873/0/381 | Prior live run |
| RC-6007 | RECOMMEND_APPROVE | NEED_MORE_INFORMATION | RECOMMEND_APPROVE | PASS / 4, PASS | DISAGREEMENT | 2.477 | 2632/1344/270 | Prior live run |
| RC-6008 | RECOMMEND_APPROVE | RECOMMEND_APPROVE | RECOMMEND_APPROVE | PASS / 4, PASS | PASS | 2.637 | 2534/0/235 | Prior live run |
| RC-6009 | RECOMMEND_DENY | NEED_MORE_INFORMATION | RECOMMEND_DENY | PASS / 3, PASS | DISAGREEMENT | 2.356 | 2472/1344/197 | Saved output, offline revalidation |
| RC-6010 | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | PASS / 1, INCOMPLETE | PASS | 2.502 | 2658/0/181 | Prior live run |
| RC-6011 | RECOMMEND_DENY | NEED_MORE_INFORMATION | RECOMMEND_DENY | PASS / 5, PASS | DISAGREEMENT | 3.544 | 2803/0/385 | Saved output, offline revalidation |
| RC-6012 | MANUAL_REVIEW | MANUAL_REVIEW | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED / 2, PASS | PASS | 2.054 | unavailable | New live run; prior network failure not retried |
| RC-6013 | RECOMMEND_DENY | NEED_MORE_INFORMATION | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED / 3, PASS | DISAGREEMENT | 2.302 | unavailable | New live run; deadline check failed and manual route took priority |
| RC-6014 | NEED_MORE_INFORMATION | NEED_MORE_INFORMATION | NEED_MORE_INFORMATION | NEED_INFORMATION / 3, INCOMPLETE | PASS | 2.461 | unavailable | New live run |
| RC-6015 | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | DUPLICATE_OR_PROCESSED | PASS / 2, INCOMPLETE | PASS | 2.853 | unavailable | New live run |
| RC-6016 | RECOMMEND_APPROVE | NEED_MORE_INFORMATION | MANUAL_REVIEW | MANUAL_REVIEW_REQUIRED / 8, PASS | DISAGREEMENT | 8.780 | unavailable | New live run; server manual-review condition |

### Final metrics and task status

- Proposed-route accuracy: **9/16 (56.25%)**. Effective-route agreement with expected routes: **13/16 (81.25%)**. Route disagreements: **7**; disagreement alone is not a validation failure.
- The six new API calls took **3.550 s mean**, **2.054 s min**, **8.780 s max** end to end. Generation-time metrics for these six are unavailable. Previously recorded generation times for the ten reused cases (RC-6001 and RC-6003–RC-6011) were **2.705 s mean**, **2.356 s min**, **3.544 s max**.
- Historical usage remains **28,497 input / 2,688 cached / 2,673 output tokens** for the previously measured responses. Usage for the six final calls is not exposed by the application, so cumulative token totals cannot be calculated. The earlier RC-6002 usage remains in the historical section and is not the final RC-6002 result.
- RC-6009 and RC-6011 offline revalidation both passed with effective `RECOMMEND_DENY`; their isolated replay copies reached `AWAITING_DECISION` with no authorization. The retained completion database contains six new analysis runs, zero manager decisions and zero authorizations. No manager confirmations were attempted in this batch.
- The separate completion database is retained at `<local-test-directory>/f4-phase4-completion.sqlite3`.

| Task | Evidence-based status | Note |
|---|---|---|
| F4-01 | PARTIAL | Fresh seed import and integrity evidence reused; reset/idempotence were not rerun. |
| F4-02 | PARTIAL | Existing validator evidence reused; full category and boundary matrix was not rerun. |
| F4-03 | DONE | Results are available for all 16 cases; six new live requests, ten prior results reused. |
| F4-04 | DONE | Prior targeted access-control, route-revalidation and Human Gate checks passed. |
| F4-05 | DONE | Prior targeted repeat, uniqueness and atomicity checks passed. |
| F4-06 | DONE | Prior focused client/contract/error tests reused; all six final live API calls completed successfully. |
| F4-07 | DONE | Prior five-route and browser/Cyrillic/customer-view checks reused; no screenshots were saved. |

F4-01 and F4-02 remain partial; therefore the phase cannot be marked fully complete without the additional checks explicitly excluded from this run. `PLAN.md` was not changed; its recorded statuses remain as-is.

## Final diagnostic review

RC-6002: unresolved DAMAGE risk; RC-6013: unresolved CONFLICTING_FACTS risk; RC-6016: OTHER reason for second item. All three passed structure, sources and mandatory facts checks. Manual review is retained as a conservative limitation; no proven validator defect established. No additional model calls or tests were performed for this diagnosis.

## Final manual UI verification (2026-12-11)

| Scenario | Actual result | Status |
|---|---|---|
| Manager interface | Case queue, order details and analysis controls displayed | PASS |
| Customer interface | Public case details and dialogue displayed without internal analysis | PASS |
| RC-6014 | Manager decision REQUEST_INFORMATION recorded; no authorization created | PASS |
| RC-6015 | Case closed as duplicate; previous return history identified | PASS |
| RC-6016 | Manual review required; route disagreement and server justification displayed | PASS with limitation |

Screenshots were prepared for all five scenarios. RC-6016 remains a mismatch against the expected approval route. A separate manager decision is not confirmed by the screenshots. No bypass is evidenced. The full boundary matrix, macOS execution and final Git review remain unverified.

## Revision verification (2026-12-13)

13.12.2026: полный набор автоматических тестов — 129/129 PASS (16,881 с), включая 16/16 эталонных сценариев через валидатор и workflow. Все три замечания к маршрутизации устранены и проверены в интерфейсе: RC-6002 и RC-6013 — RECOMMEND_DENY, RC-6016 — RECOMMEND_APPROVE. По RC-6016 менеджер подтвердил решение, итоговый статус «Возврат разрешён»; до подтверждения разрешение отсутствовало. Состав созданного разрешения отдельно визуально не проверен.

Исторический результат: LLM 9/16 (56,25%), сервер 13/16 (81,25%), включая два офлайн-пересчёта. С учётом повторных проверок трёх исправленных обращений совпадение с эталоном составляет 16/16 (100%, +18,75 п. п. к историческому серверному результату). Это совокупность проверок разных версий, не единый новый прогон LLM и не оценка точности на новых данных. Запуск macOS не подтверждён.

| Case | Historical server route | Corrected server route | Evidence |
|---|---|---|---|
| RC-6002 | MANUAL_REVIEW | RECOMMEND_DENY | Live UI, PASS, C-2 |
| RC-6013 | MANUAL_REVIEW | RECOMMEND_DENY | Live UI after earlier revision, P-1/C-2 |
| RC-6016 | MANUAL_REVIEW | RECOMMEND_APPROVE | Live UI, PASS, manager confirmation and final status |

Regression coverage: C-2 DAMAGE with package and textual context, actual or uncertain damage, damage outside selected quote, conflicts; C-3 joint return with OTHER or NOT_SUITABLE, unrelated items and missing joint evidence. Full suite includes access, database, API errors, route integration and Human Gate. Expected negative-test warnings are not failures.

Windows command: ` .\.venv\Scripts\python.exe -m unittest discover -s tests -v` (without leading space). Result: `Ran 129 tests in 16.881s`, `OK`.

Screenshot evidence: RC-6002 recommendation (`screenshots/6002.png`, filename to verify locally); RC-6016 final status (replace `screenshots/05-RC-6016.png` before submission). The queue can show a stale status until refresh. No fresh full 16-case provider run or macOS run was performed. Historical sections above are retained as records of earlier versions.
