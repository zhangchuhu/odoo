# Request-bound local research bridge

## Dual-platform card-only-v1 snapshots

For sorted SHEIN search, verify the enabled extension name, load path, ID
and version (0.10.14, marker-sort-v1) in Chrome extension details. Use only the matching
SHEIN 运营中心绑定版 action. The ordinary collector.html panel is also present
in the current version. Never infer an outdated extension from this panel.
For SHEIN sorted searches, use the normal Chrome window even if the browser
tab API is unavailable. Reuse the unique matching first page. When absent,
only for a newly issued search with no pending action, open a new tab with
Cmd+T, select its address bar with Cmd+L and paste `https://us.shein.com/`.
Check the actual URL. Correct a mistyped address in that new tab once by
pasting the full URL again. Preserve the actual path and query parameters.
Stop on duplicate targets.

For every new or corrected SHEIN query, ignore suggestions and submit only
with the Search button. Enter/Return is reserved for address bar navigation.

Reuse an already verified matching first page. An extra or missing word
means a different query. Leave unrelated tabs untouched and open a fresh
task tab when no exact match exists. When an editable search field is
present, skip the entry click. Only on the settled US storefront root, in the
original foreground tab with no pending submission or obstruction, a Search
container may have a button but no editable field. Click its unique enabled
Search button once with `await app.click(searchEntryId)`. Wait for the same
tab to settle and read a fresh `getAXState`. Locate the editable Search
combobox or text field on the home page or a US `/pdsearch/` page. Treat a
default query as old input. Never sort or collect its results. Stop on
ambiguity, a challenge, or unexpected navigation. If the field is still
missing, report `search_input_missing`. Never retry the entry click.

1. Replace the entire site search value with `await app.setValue(inputId, query)`.
2. Read the input again with `getAXState`. Require its full Value to equal
   the assigned query exactly. If old text remains, correct and recheck once.
   A focused search field can render its changed text inline after
   “搜索文本字段 (settable)” without a literal Value: label. Verify the same
   field and its focused row agree on the entire assigned text. An explicit
   Value: takes precedence. Ignore placeholders, accessible names and the
   previous results heading. Never submit a mismatch.
3. From the new state, click the unique enabled Search button for that input
   once with `await app.click(searchButtonId)`. When AX omits the button,
   a fresh same-window screenshot may instead identify the unique, enabled
   magnifier beside that field for a single precise click. Never try both.
   Stop if missing, disabled or ambiguous. For unverifiable text or submit
   controls use code `page_unreadable` with symptom `homepage_controls_missing`.
4. Wait for the results to settle. Verify the complete query in the visible
   “Search results for” heading (ignoring only case and whitespace differences),
   the results URL and page one. Apply this check to reused tabs without resubmitting.

If the heading is stale or submission is uncertain, stop without clicking again,
binding or sorting. In both modes operate Sort By directly. Read the selected
value and confirm a settled, refreshed list before applying the issued
`step.fragment` to the original tab. Skip clicks for an already selected value.
Recheck the exact URL fragment, title, first page and sort. Open the matching
extension and check the term ID, query, sort and starting batch. Only when
ready, click **采集当前首页** once. Opening the popup only reads status.
Keep the task tab selected in its original window until export. Another
window may have focus. The popup can stay open or be reopened for status
checks. Never click start again to recover a missing response.
Do not restart on uncertain delivery. Reconcile saved batches first.

Use the task's Chrome tab and the platform popup for the batch protocol.
This mode requires no legacy window registration or “连接当前任务” action.
Use the host's verified initial status when supplied, otherwise start with
`binding_status`. Resume an existing `binding.gallery_step` first. Use the exact
single-line commands in this request for `--operation binding_status` and
`--operation search_next`. Never request the next step as a health check.
If exec_command returns a session_id, poll that same command with empty
write_stdin input within the task budget. Never reissue it on empty output.
Use a safely quoted single-line JSON pipe only for small control messages.
Never use heredocs, here-strings or temporary scripts. Redirect exact exported
files to stdin unchanged. Never put their contents in shell arguments. Stop on a permission denial. Reconcile unknown writes before retry.
Only when a browser is needed, start with a standalone
`let app = await cua.getApp("Google Chrome");` as in the window readiness probe.
Set `timeout_ms=90000` for task CUA calls. Verify and reuse the ordinary
Chrome window and task tab within this session. Reacquire after a CLI restart.
If `getBrowser`, `createBrowserTab` or tab enumeration fails, continue through
the verified native window. After a native timeout or tool reset, reacquire
and check the page, downloads and receipts once, read-only. Report an outage
only if native access remains unavailable. Stop on permission or policy
denial or user interruption. Window readiness alone does not verify the site,
login, extension or callback.

For a manifest use the exact `gallery_url`. Only if absent, replace the
fragment of `detail_url` with `#codex-gallery=<item_id>`, preserving the query.
On recovery, open one replacement tab for this same product only if the
original task tab is gone and no action is pending. Recheck identity and
variant before reading. Never repeat uncertain clicks, exports or writes.
Continue from the acknowledged identity and zero-based image order, using
`reconcile_image` for unknown uploads. Leave `import` and `reconcile_import`
to the host. Receipt-only steps do not need a new page. A browser outage
pauses the gallery. After Chrome and callback readiness checks pass, the worker
can reattach to the original receipts once per unchanged gallery step.
Login and verification waits do not qualify for this browser recovery.
A frozen ranked gallery reports `ranked_browser_retry` on its first browser
failure at a manifest or image step. A second interruption at that same step
reports `ranked_browser_wait`. Resume records operator approval for that wait.
The worker must verify browser readiness and the original receipts before
continuing with a rotated lease token. Both paths retain the request, epoch
and ranking. Neither grants extra time or reruns search.

### Diagnose a paused ranked gallery

From the repository root, read the local worker journals for one task and lease epoch.

```sh
PYTHONPATH=deploy/mercado .venv/bin/python -m scripts.report_gallery_diagnostics 871 --epoch 1 --directory .local/optimization-codex-worker
```

The report validates the archived request and snapshot and reads up to 80 recent
events in UTC. It does not start Chrome, resume the task or submit evidence.
Check `pending_step`, `manifest_saved` and `confirmed` before interpreting failures.

* `browser_start` gives the inferred operation and requested timeout in milliseconds.
  `browser_end` gives the status and elapsed milliseconds between matching CLI events.
  Multiple operations in one call are labeled `multiple`. Unpaired completions have
  unknown duration. An oversized event is discarded and marked `event_dropped`.
  A missing end alone cannot establish a timeout.
* `browser_failure` reports a classified tool error. `agent_stop_signal` is only
  a hint from the agent. Check accepted bridge events for actual progress.
  Older journals cannot reconstruct missing operations or durations.
* `gallery_recovery` records readiness failures, reattachment or a rejected resume.
  Check the worker's Gallery readiness messages to distinguish Chrome and callback failures.
* The SHEIN panel shows the read phase and counts of images excluded at each check.
  During traversal, the last failed read is shown with the photo number if retries run out.
  These counts are local to the panel. Worker diagnostics retain fixed labels and
  timing data without scripts, tab contents, URLs or raw tool errors.

For SHEIN and Mercado manifest steps with `export_prefix`, use the provided `gallery_url`
as-is. Click **读取当前图库**. For SHEIN 0.5.1+, check the visible panel
in a screenshot if the snapshot omits it. SHEIN 0.10.14 reads each position in
thumbnail order, including repeated previews, and waits for a stable visible
original. Each position must yield a distinct original. Keep the product and selected variant unchanged throughout the read.
When the panel offers **导出单件失败回执** for a verified product-specific
gallery error, submit `--gallery-unavailable IDENTITY` through the return
socket CLI with the exact current identity from `binding.gallery_step`.
This sends `candidate_failure` with stage `gallery` and code `gallery_not_available`.
Do not download or submit the failure file as well.
End the invocation on the accepted decision. On `gallery_retry`, read the
same product afresh. Never replay a previous file. Two distinct failed
attempts skip that product and advance the ranked queue until the target
or candidate pool is exhausted. Preserve uncertain requests for reconciliation.
Older SHEIN
panels show a single JSON paragraph. Only submit its complete, copied
observation for this identity with every original present.
If the Mercado viewer initially reports
`gallery_thumbnail_only`, recheck the same product and variation and retry
once after the viewer loads. Never substitute previews. When the ordered
originals have been verified, click the first line of **导出图库清单**
using a screenshot. The center of a wrapped link can miss the text.
Confirm the download completed before submitting it.
Match the exact newly downloaded basename against this step's prefix,
32 lowercase hexadecimal characters and `.json`. Feed that file unchanged
to the request bridge on stdin. It contains the complete
`direct_gallery_manifest` message. Do not enumerate downloads or reconstruct
URLs from clipped accessibility text. After acceptance continue with
`binding.gallery_step` and the zero-based image order.
Otherwise follow `binding.next_operation`. A sealed plan resumes at `search_next`.

Always start preparation with `binding_status`. Its next operation takes
precedence over the general instructions elsewhere in this document.

When asked for `generate_search_terms`, inspect the first source image and
send exactly `source_artifact_id` (string), `viewed_source_sha256` and
`profile` (the full visual profile) in data. Correct an invalid profile
against the reference and retry that operation. The Worker uses verified
archives and the source profile. Skip all autocomplete steps, including
screenshots and unavailability reports. Wait for `search_next` before
using the site. Submit each assigned search term in full, ignoring dropdown
suggestions. Normal search, sorting and product evidence still apply.

Only when asked for `prepare_suggestions`, inspect the source, call it and read
the actual platform autocomplete. If only suggestions or their screenshot
are unavailable while search still works, submit
`{"operation":"suggestions_unavailable","data":{"reason":"suggestions_unavailable"}}`.
For this legacy flow send the source visual profile as `data.profile` to `seal_suggestions`.

Both paths return the same query format.
For `plan`, use the same profile as `data.visual_profile`, include the task
strategy and design profile, and send all the sealed strings (one to four for V5) from
`selection.queries[].text` in order as `data.queries`. The bridge retains
the source labels. On resume at `plan`, read the entries from `binding.queries`.
If Chrome cannot be operated, send
`{"operation":"page_blocked","data":{"code":"browser_unavailable"}}`.
For CAPTCHA or login, use `captcha_required` or `login_required` and stop
after acknowledgement. Never use suggestion fallback for an access block.

Start on the selected platform's verified search results tab. Use the source reference and sealed plan. Follow the Worker term, protocol-specific popup controls and exact exported packet filename. Reconcile an interrupted export against that term's last confirmed batch. Do not register a dedicated browser window for this mode. Search actions and receipt checks follow the continuous-search section below using the current platform's extension.

For `homepage-continuous-v1` with SHEIN sort_code, follow the order above.
Submit original exports in sequence via `search_term_save`. Reconcile uncertain
writes via read-only `binding_status` and saved files. Once the original write has ended, recover a missing reply by replaying only the identical file. Only after the Worker confirms that exact
terminal round and count, replace its fragment with the returned `ack_fragment`
and click **确认 Worker 回执**. The next step may already refer to another sort.
Reuse the original tab for that sort after acknowledging the previous one.
For unsorted steps use the supplied fragment and **采集当前首页**. Stay on page one while the extension scrolls and saves screenshots. Import all exported shards in sequence. On Mercado the Worker also unlocks card visual review for a partial homepage after two attempts without progress at the same checkpoint. Follow its returned stage. A partial homepage is recorded separately from an evidenced end or empty page. Follow round_end and gallery instructions below.

For a Worker step with protocol `homepage-batch-v1`, verify the popup reports the same protocol. Apply the exact fragment on the verified results tab and click **读取本批卡片** once. The extension positions the viewport, saves one screenshot and exports the batch. Submit the exact downloaded packet and acknowledge its terminal receipt as described below. A terminal packet receipt releases only that viewport's cache. Follow the returned stage before moving the page again. Only a new search step authorizes another viewport. Reusing a fragment reuses the same position. Preserve progress and report an interrupted stage. At `round_end` follow the handoff below.

For all homepage modes, acknowledge the terminal batch receipt first when present. At `round_end`, if `step.round_submission` is present the Worker owns submission. Never call `submit_staged`. For `gallery` read `binding_status` and follow `binding.gallery_step`. For `continue` call `search_next` once. For `complete` stop immediately without further calls. For `blocked`, `reconcile` or unknown outcomes stop and report. Check status after a timeout before doing anything else. Never replay a write on timeout. Only for a legacy round without this field call `submit_staged` with the actual UTC observation time and follow its receipt. After `finish`, a prepared request continues at `search_next`. A resolved request is complete.

At the visual step stay on search results. Use visual_candidate_status to inspect the bound card thumbnail and submit_visual_verdict with its receipt. Never open a product page to complete a card. For current homepage rounds compare visible sleeve length on garments with an upper piece and hem length on dresses and skirts. A clear mismatch excludes the candidate. When the reference establishes the length but the card obscures it, record it as unknown. Ignore top body length. On the legacy continuous-v1 protocol follow search_next until finished, then submit_staged. Only the gallery stage opens detail pages. Verify the current product and variant, set #codex-gallery=<product ID>, use the gallery reader; only fully matched ordered originals can go into direct_gallery_manifest. Follow direct_gallery_image and each product import receipt, then finish. A browser-wide outage or verification is a resumable pause.

## SHEIN snapshots with `collection_mode=shein-codex-v1`

The workbench starts a Codex session for the new snapshot. Use these steps for its browser and return operations. The homepage suggestion and design-profile schemas below still apply. The interactive dispatcher supplies the request-scoped socket and private temporary directory.

### Continuous search snapshots (search_mode=continuous-v1)

This continuous-v1 section excludes SHEIN sorted homepage rounds. Use this section in place of legacy step 2 below. The Worker version selects the search mode from the immutable snapshot. Call `search_next`, submit its query in the task tab and apply the exact returned fragment to the observed results URL. Verify step.protocol is continuous-v1 and the popup status reports that same protocol. Open the SHEIN extension and confirm the **开始连续采集** control (extension 0.3.0 or newer). Click **开始连续采集** once for the term; the extension continues when the popup closes. A missing control is a version/activation issue. Recheck the query, fragment and loaded extension before collecting.

The extension records each viewport before scrolling. Wait for its terminal status, or reopen the same popup and use **刷新状态**. When an interrupted run has a durable prefix, use **导出已保存批次**. If the original tab closed or the browser session restarted, open the same validated results URL and term fragment. Use **原标签已关闭，结束并补交** to export an existing durable record, including a known empty prefix. A verification pause must first be resolved. Follow the exact export filenames from the extension or Chrome download history. Normal filename: `shein-term-<term_id>-<first_batch>.json`. Send each file unchanged, in order, by redirecting it into `optimization_worker.research_bridge_socket`. The packet operation is `search_term_save`. On lost response resend the identical file; on a missing shard re-export for the same term. Never list the Downloads directory or synthesize a terminal packet. If the popup shows a verification or login barrier preserve the term and report the actual barrier.

For legacy unsorted steps only, acknowledge the extension cache when step.receipt.terminal is true and the Worker has returned a terminal receipt matching the armed term and the extension's exclusive final batch count. Apply `#codex-term-ack=<term_id>~<confirmed>~<encoded query>` on the same results URL and use **确认 Worker 回执**. If the return step is search, use its exact fragment for the next query or continuation. If it is detail, proceed to step 3. If the extension is unreachable after a recovery attempt, call search_term_pending with term_id and confirmed (the Worker’s last exclusive batch_index). Process any authorized detail step. An awaiting_term step means reopen/resume the original durable export and reconcile before advancing; if the window remains inaccessible report the actual browser blocker. An interrupted handoff with unknown extension state is pending recovery, even when the Worker has received zero batches.

### Legacy single-viewport search and common subsequent stages

1. Read the reference and follow the preparation steps returned by `binding_status` to bind the plan. On resume, reuse the signed plan. Use `search_next` with empty data to get the active query and its operation-specific URL fragment.
2. Search or resume that query in the task tab. Apply the returned fragment to the actual results URL, click the SHEIN collector toolbar icon once to export the current batch. At the end of the term append `~end` to the fragment before clicking. The popup exports a complete `search_save` JSON request, including viewport evidence, for the current operation. Read only the exact file `$HOME/Downloads/shein-search-<operation_id>.json` and send it unchanged to the socket. On a lost response reuse the same file. Use the returned step after every batch. For a tiered SHEIN plan, 30 newly observed distinct products with visible sales, or the end of the homepage, pauses search to process its candidates. Follow the returned stage. Resume search with search_next only when the Worker requests the next tier. Stop at 15 actual visual decisions or exhausted terms.
3. In detail and visual review, use `detail_next`, the page's **读取当前商品** control, and `detail_save`. Use the product's `#codex-visual=<id>` reader for `direct_visual_photo` (a verified variant thumbnail is sufficient for visual review). Inspect the returned image through `visual_candidate_status` before submitting a visual verdict. At `finished`, send `submit_staged` with the actual UTC observation time. The Worker rebuilds and checks evidence against the frozen queue.
4. In gallery collection, read `binding_status.gallery_step` after each confirmed step. Use `direct_gallery_manifest` with the observed product, selected variant and ordered photos; use `direct_gallery_image` with the requested identity and zero-based position. Let the Worker perform per-product import and reconcile any unknown receipts. At the final step use `finish`. For a task-wide browser or verification interruption preserve pending products and report the actual block.


`{"operation":"binding_status","data":{}}` returns the current request's bound tab and window, plan match, completed query count, ordered queries, and live-guard status. This is a fenced read, not permission to switch tabs; the collector displays its own tab and match state. A tab ID alone does not establish current browser liveness.

## Homepage research (`card-home-v4`)

This section applies only when the snapshot explicitly selects `card-home-v4`.
For Mercado México, classify a one-piece dress resembling the user's reference
as `dress`, with subtype and first search anchor `vestido fiesta`, when its
visible overall design combines a dressy lace or openwork appearance, a defined
waist and a flared midi-to-long skirt. A shirt collar, short sleeves, buttons or
ruffles may provide supporting evidence but are not individually mandatory. Use
`party` / `fiesta` in the style or occasion when the visual impression supports
it. Do not use this rule for every lace dress: casual, beach, sleepwear or
clearly incompatible garments retain their observed category and style. If the
image is ambiguous, record uncertainty instead of inventing party details. The
internal category remains `dress`; this is a subtype and search anchor, not a
Mercado category ID or a claim that suggestions are popular.

Read the task source image first. Before binding the search plan, call
`prepare_suggestions` with `source_artifact_id`, `viewed_source_sha256`,
`category`, and `anchor`. Use an accessible Mercado México browser to read the
actual search input and visible suggestions. Call `record_suggestions` with
`page_url`, `prefix`, `visible_input`, `state`, `suggestions`, and `screenshot`;
each suggestion has `text` and its one-based visible `position`. The transport
encodes the screenshot as base64. Use `observed` only for an actual visible
nonempty list; use `unavailable` or `unverified` when it cannot be confirmed.
Do not save a verification page or send a CAPTCHA image. If no screenshot can
be captured because the browser or page is unavailable, report
`suggestions_unavailable` with `reason` equal to `browser_unavailable`,
`page_unavailable`, or `suggestions_unavailable`. This is a host report, not
an observed empty list. A CAPTCHA is not an unavailable-suggestions report.

Call `seal_suggestions` with the source `visual_profile`. Keep the three
Spanish profile seeds separate from the queries returned by the worker.
For new Mercado México card-only homepage rounds with `search_group_schema=5`,
the worker seals one to four Spanish searches in exact, similar, expand and
fallback order. Expand uses category, audience and verified style. Fallback
uses category and audience. Missing evidence can skip groups or pause the task.
Submit every returned text in order with `card-home-v4` and the same profile.
Do not add terms, use `seal_expansion`, change sorting or pad a short list.
Use `search_next` for the first page of each search. Resume the original terms
and digest when the lease changes. Keep all observed suggestions verbatim.
If suggestions are unavailable, continue with the verified source profile
and `seal_suggestions` after reporting unavailability.

The following expansion instructions apply only to legacy Mercado plans
with three initial queries. The initial queries can differ from the anchor.
Use `binding_status.card_v3.next_page` and `queries` for the next task-owned
search. Search and scroll only the first result page. When all selected home
pages are complete and expansion is needed, call `home_expansion_options`
with empty data; send its returned `queries` unchanged to `seal_expansion`.
An empty returned list means no further recorded related suggestion is
available. Never navigate a next-page link. The host freezes a queue from
clearly attributable card sales over 100, verifies detail sales, and separates
the user's configured threshold from supplemental candidates.

For an interactive CAPTCHA, first wait briefly for noninteractive completion.
Before each permitted interaction, call `reserve_captcha_attempt` with `stage`
(`suggestions`, `search`, `detail`, `visual`, or `gallery`) and a unique
`action_id`. A confirmed response returns attempt 1, 2 or 3; repeating an ID is
idempotent. Each verification event has at most three attempts, retained across
stages, browser reloads and leases. A new budget requires both a consumed verified
page observation and subsequent durable collection progress. Historical task-wide
attempts remain recorded as unassigned; their relationship to an event is unknown.
Never submit or log verification content or screenshots. If the
challenge requests a message/email code, the browser is unavailable, or the
attempts are exhausted, call `arm_home_verification` with stage `search`,
`detail`, or `gallery` when the current page is already bound (use `gallery`
for the pending gallery item), then click **验证完成后自动恢复任务**
in the collector, call `page_blocked` with `captcha_required`, and stop. If the
watch cannot be armed, preserve the wait and use the manual recovery entry.
After a reservation succeeds, report `captcha_attempt_diagnostic` with exactly
`action_id` and `event`. Use the reserved action ID: report `action_started`
immediately before the browser interaction, `tool_succeeded` or `tool_failed`
after it returns, then the observed state `page_blocked`, `page_cleared`,
`page_changed`, `tab_closed`, `browser_unavailable`, or `page_unknown`. These
are host reports, not independent proof that the page accepted the action.
If an attempt was reserved but no interaction will be made, report exactly one
of `action_not_started_human_required`, `action_not_started_control_unavailable`,
`action_not_started_browser_unavailable`, or `action_not_started_uncertain` as
the observed reason, using the same action ID. Do not guess. A missing report
when the task waits is recorded as `action_not_started_unknown`; this means no
start was reported, not proof that the browser was never operated. Reservation
still consumes an attempt. Do not send `attempt_reserved` or the automatic
unknown marker yourself.
Never send verification text, images, URLs, coordinates, or raw tool errors.
If `binding_status.failure_code` is `browser_unavailable`, report that code
through `page_blocked` and stop. Page identity must be checked after any
successful verification.

## SHEIN US homepage research (`shein-home-v1`)

This section applies only to snapshots selecting `shein-home-v1`; historical
SHEIN tasks retain their original protocol. Read the source image, prepare an
English category anchor with `prepare_suggestions`, observe actual suggestions
on `us.shein.com`, and record the matching visible input and screenshot with
`record_suggestions`. Report a real unavailability instead of inventing a list.
The visual profile always has three query_seeds. For fresh SHEIN US card-only
homepage rounds, the scoped worker can seal V5 with SHEIN_FOUR_GROUP_SNAPSHOTS=all
and the server snapshot marker search_group_schema=5. The sealed list then has
one to four nonempty entries in exact, similar, expand, fallback order. Never
pad, reorder, append or replace them. Missing evidence may pause the task.
Resume with its original digest and queries even after the switch is off.
Other SHEIN snapshots keep the original three initial queries.
Use `seal_suggestions` and bind its returned queries with strategy `shein-home-v1`
and the same design-profile schema below. Use the task's existing minimum sales,
minimum reviews and result limit.

Only for legacy bound sessions, connect the SHEIN collector and use **恢复本任务采集进度**. Search only the
current query's homepage, and use **Collect current search query** to save
visible, product-scoped cards and screenshots. A visible explicit no-results
message ends the query; its recommendations are not search results. When the
broker returns `sales_target_reached`, open the next candidate directly, even
if fewer than three homepages are complete. While search remains open, use
`home_expansion_options` and `seal_expansion` for additional observed terms.
Never follow a next-page link. For each queued product, open the next candidate
and use **Collect current detail** to verify identity and visible review count.
The task threshold applies to the search-card sales, not a recommended product
or a fabricated detail-page value. Missing or insufficient reviews exclude the
candidate; rating is optional.

For a new SHEIN snapshot with `detail_mode=codex-v1`, claim the next detail
with `{"operation":"detail_next","data":{}}` after the search queue freezes.
Open the returned URL in the same product tab and click **读取当前商品**.
Pass its complete JSON as `observation` and the returned `operation_id` in
`detail_save`. On a lost response resend the identical payload. Continue from
the returned step. A blocked page or unavailable browser requires waiting.
If the page positively indicates that this item is unavailable or has redirected
to another product and the reader is absent, submit an observation containing
only `read_id=step.navigation_attempt_id` and `status=product_unavailable`
or `product_redirect`. Reuse that attempt ID on transport retry. Use a new
navigation attempt only after observing the page again. An inaccessible
browser, lost connection or verification screen is a task-level wait.
After a visual decision ask for the next step again.

For a visual candidate, show the product's main gallery and choose **核验并保存当前候选原图**.
Read the saved photo via `visual_candidate_status`, compare it with the source
image, then call `submit_visual_verdict` with `submission_id`, `receipts`,
`candidate_primary`, `secondary`, `styles`, `occasions`, and `features` using
the existing card-v3 design vocabulary. For SHEIN, a visual-v2 payload containing
`critical_conflict` returns `visual_unexpected_critical_conflict`. Remove that field
and resubmit with the same verified photo receipts. A rejected verdict can include a fixed
`code` such as `visual_decision_conflict`, `visual_photo_unverified`,
`visual_photo_mismatch`, `visual_detail_changed` or `visual_invalid_input`.
Report the actual fixed code in the page diagnostic; a rejected verdict or
`visual_photo_slot_invalid` does not establish that the product page is unreadable.
For SHEIN, read the returned `visual.decision` when present. On `retry`,
read `visual_candidate_status` again, compare the verified photo with the
source and rebuild the verdict using a new submission ID. Retransmit an
unchanged request with its original ID. On `skipped`, open the next candidate.
On `wait`, the worker has saved a task-level diagnostic. On
`visual_page_unverified`, restore the request-owned product tab, verify the
expected detail and retry the same submission.
After all candidates are assessed,
stage and submit the result, and complete the requested galleries. Preserve
confirmed checkpoints if the page, browser, or verification is unavailable.

## Mercado Libre candidate photos and visual decisions

For `visual-v2`, the plan contains the fields in the plan example below plus
`strategy: "visual-v2"` and `design_profile`. `design_profile` has exactly
`primary`, `secondary`, `styles`, and `occasions`. `primary` has exactly
`category`, `components`, `length`, `shoulders`, `structure`, `silhouette`,
`fit`, and `sleeve_length`. Use the same stable English labels for source and
candidate observations, and the internal category code for `category`. Use
`null` for unknown; use `{ "status": "not_applicable", "value": null }`
only where a field really does not apply. For example, components can be
not applicable to a single dress, while an obscured length is unknown.
`secondary`, `styles`, and `occasions` are arrays of visible, specific labels,
or `null` if unknown. Do not infer evidence from the title or use color/size.
For `visual-v2`, submit the confirmed photo receipts using exactly
`submission_id`, `receipts`, `candidate_primary`, `secondary`, `styles`,
`occasions`, `critical_conflict`, and `features`; the host computes the outcome.
The same `candidate_primary` fields and label vocabulary are required. Record
`critical_conflict` only when conflicting construction is visibly supported.
The task's configured sales threshold applies. Finish only after reaching its
target or exhausting the initial and available expansion searches, with no
detail-count or elapsed-time stopping rule. Existing v1 instructions below
apply only to historical tasks.

Once the collector confirms a candidate's sales threshold, open the first item in that candidate's visible magnified gallery and choose **下载候选首图供款式核验**. The extension reads the first photo, skipping any leading video, and gives the host a Chrome download receipt. The host validates the assigned file, saves the image digest, and issues a persistent photo receipt tied to the task, candidate and selected variant. For an additional angle, display that gallery position and enter its position before downloading.

Call `visual_candidate_status` with empty data to obtain the pending candidate and the staged paths, sources and receipts for its verified images. Read the candidate image file and the source garment image. To save the verdict, call `submit_visual_verdict` with `submission_id`, `receipts` (first photo first), `status`, `reason`, `category`, `match_level` and `features`. A qualified result uses `qualified` with a null reason. A visual rejection uses `rejected` with `visual_category_mismatch` or `imagery_ambiguous_or_inaccessible`, and null match level and features. Use the same submission ID and data if the response is lost. After a confirmed verdict, restore progress in the collector before requesting the next candidate.

The host fences the current lease and verifies the saved image bytes and candidate order before committing the decision and its receipt together. The browser guard is required when obtaining the photo. The committed photo can be reviewed and submitted after the browser focus has moved. A qualified first photo is reusable in the full gallery when its source URL, variant and file digest match.

## Search and full galleries

After connecting the collector, use **恢复本任务采集进度** to load its bound plan and checkpoints. `saved_query_groups` counts durably saved groups. After staging and submitting qualified candidates, read `binding_status.gallery_step` in the same invocation. It provides the next candidate identity, detail URL, and where applicable image source and zero-based order. Submit the requested manifest or image, then read the status again. For `reconcile_image`, send the identity and order with `artifact_id: null` to look up the original scoped receipt. At `finish`, submit the empty finish operation. A resolved request reports `complete`.

For a manifest, open the requested qualified product in the task tab. For Mercado Libre, open the selected variant’s first full-size photo and choose **从第一张放大图逐项核验并回传图库**. The collector advances visible viewer controls and saves each observed photo in order. When the viewer does not expose a reliable count or navigation control, use **记录当前可见原图** for each full-size image of the selected variant in page order. **回传有序图库清单** submits versioned structured evidence: the complete visible thumbnail order, corresponding original URLs and selected variant. It does not capture a screenshot. If the complete order cannot be verified, preserve the draft and stop rather than infer missing entries. **保存此候选全部原图并入库** downloads the confirmed candidate’s original images with Chrome and checks each business receipt before continuing. If this button is unavailable, for each image step use Chrome’s Save Link As on the matching verified link and save it to `gallery_step.save_path`. Call `image_saved` with only the specified identity and zero-based order. The host verifies the file and checks the business artifact readback before advancing. On restarting the interaction, read the new status to obtain the current save path. Existing screenshot-based gallery receipts remain valid and are not converted.

When three query groups match the prior verified checkpoint, the service restores the already reviewed candidate prefix for this same Odoo task. The collector may then show one or more saved details without a click in the new session. Read `binding_status.details` for the saved count, restored count, source request and epoch, and last verified identity. When they agree with the collector, click **在任务标签打开下一候选**. The broker selects the next product from the saved candidate order. The collector opens that product on the bound tab and verifies the page identity before bringing it to the foreground. A freshly restored rejection counts as a reviewed candidate.

For `candidate_images_pending`, read `gallery_step` first. Reconcile any uncertain image receipt before restoring the browser binding. With a live matching guard, continue with the indicated manifest, image, or finish. After an extension reload or browser restart, use the dedicated control page to confirm the marked window and create a replacement task tab if the host requests a rebind. In the task-bound collector, choose **打开当前合格商品图库**. The host issues a challenge for the next candidate in the archived result. The extension opens the detail on the bound tab and verifies the active tab, product identity and detail URL. A fresh gallery confirmation establishes the guard. Continue from the original manifest or image receipt. This stage uses the archived evidence directly.

For a directly observed failure specific to the currently verified product, call `candidate_failure` with exactly `identity`, `stage` (`detail`, `gallery`, or `image`), and `code` (`gallery_navigation_failed`, `gallery_not_available`, `product_not_available`, or `gallery_image_failed`). The active gallery guard and original lease must still be valid, and uncertain uploads must first be reconciled. After an accepted report, end this invocation: the host starts a fresh attempt, or moves to the next product after a second distinct failure. Do not report a failure solely because no progress was saved, or because of a browser, extension, login, CAPTCHA, tool, or binding problem. Those conditions must retain the existing waiting/reconciliation behavior.

During initial research, after the collector has complete evidence, connect the task-bound collector and click `回传当前任务证据`. Once it confirms staging, call `{"operation":"submit_staged","data":{"observed_at":"2026-11-20T00:00:00Z"}}`, replacing the example timestamp with the real UTC observation time. The browser extension sends the JSON to the local broker; the worker reads only the exact current request and lease epoch from its private ledger. It requires a live guard and uses the existing evidence validation and submission path. A staging confirmation is not a successful business submission. No Downloads access is required.

The dispatcher may be constructed with `bridge_factory`, which creates a `ReturnBridge` bound to the selected request. It opens a private Unix socket only for that invocation. Codex receives `OPTIMIZATION_RETURN_SOCKET` and a minimal environment without the Odoo API credential. The parent owns the credential, applies the lease fence, and calls the existing collector implementation. This is a local integration primitive, not an enabled service.

The child sends a JSON object to `python -m optimization_worker.research_bridge_socket --socket "$OPTIMIZATION_RETURN_SOCKET"` on standard input. The fields are exactly `operation` and `data`; the request ID is bound by the server. Operations are `plan`, `submit`, `manifest`, `image`, and `finish`. `plan` data is the collector plan object. `submit` data has `evidence` and UTC `observed_at`. `manifest` data has `identity`, `manifest`, and base64 `screenshot`; `image` data has `identity`, base64 `file`, base64 `screenshot`, `source`, and `order`; `finish` uses an empty object. The response contains only `accepted`. Existing collector and image upload validators remain authoritative; the strict finish path requires full manifests and matching image receipts.

The socket lives in a mode 0700 temporary directory and uses mode 0600. These controls exclude other OS users; they do **not** protect the credential or socket from other processes running as the same macOS user. Do not treat this as a privilege boundary or expose it to untrusted same-user processes. The input protocol has size limits and sanitizes errors, but caller identity is not independently authenticated.

The local service checks Chrome, visual input and the authenticated callback before taking new work. The Odoo task and its receipt ledger determine whether a result has been committed.

The socket call timeout is 600 seconds. After an interrupted evidence or image submission, query the original write intent. For scoped uploads, use `reconcile_evidence` with `{"artifact_id":null}` or `reconcile_image` with `{"identity":"<bound candidate>","artifact_id":null,"order":0}`, substituting the actual order. If a receipt already supplies an artifact ID, pass it as a decimal string. Continue only after the response is accepted.

For an observed CAPTCHA, expired login, or unreadable page, send `page_blocked` with `{"code":"captcha_required"}`, `login_required`, or `page_unreadable` respectively. An accepted response saves the reason on the original task so the operator can resume it after the condition clears.

When `cua.listTabs` specifically reports that the browser access host is unavailable, use `symptom: computer_browser_enumeration_unavailable` rather than claiming an extension failure. A failed tab enumeration alone does not prove that Chrome or the marketplace page is inaccessible; check the Chrome application directly where possible.

For an extension connection failure, inspect the collector's connection diagnostics for the latest entry from the current attempt. The existing `diagnostic` object may additionally include both `extension_stage` and `extension_code`. Stages: `binding_tab`, `binding_session`, `binding_status`, `binding_anchor`, `binding_select`, `binding_confirm`, `binding_guard`, `binding_wait`, `binding_activate`, `binding_window`, `binding_task_tab`, `query_challenge`, `query_tab_get`, `query_page_extract`, `query_receipt`, `query_submit`, `collector_action`, `unknown`. Codes: `anchor_control_not_ready`, `anchor_control_missing`, `anchor_pinned_missing`, `anchor_both_missing`, `session_timeout`, `status_timeout`, `select_timeout`, `anchor_recovery_timeout`, `anchor_recovery_unavailable`, `anchor_rebind_pending`, `anchor_select_pending`, `broker_identity_unavailable`, `window_timeout`, `tab_timeout`, `session_changed_reopen`, `task_tab_landing_timeout`, `guard_ack_timeout`, `guard_binding_changed`, `receipt_query_mismatch`, `receipt_page_url_mismatch`, `receipt_page_extract_error`, `content_receiver_missing`, `evidence_not_staged`, `error`, `type_error`, `other_error`, `unknown`. For SHEIN search batch errors use the exact collector code: home_batch_unconfirmed,home_receipt_unconfirmed,home_tab_unavailable,home_capture_failed,home_capture_oversize,home_cards_changed,home_batch_submit_unknown,home_batch_rejected,home_page_binding_mismatch,home_content_unavailable,home_end_not_stable,home_finish_submit_unknown,home_finish_rejected. Use `unknown` when the current attempt has no unambiguous matching entry; never send raw messages, URLs, credentials, or unrelated older attempts.

Live probe adapter subprocesses have independent timeout settings in `OPTIMIZATION_PROBE_VISION_TIMEOUT`, `OPTIMIZATION_PROBE_CHROME_TIMEOUT`, and `OPTIMIZATION_PROBE_CALLBACK_TIMEOUT`, in seconds, default 120 and bounded to (0, 300]. `OPTIMIZATION_PROBE_MAX_AGE` controls the maximum allowed evidence age in seconds, default 30 and bounded to (0, 300]. The longest adapter timeout limits any individual probe, while evidence must be produced after its nonce was issued and remain fresh after all three probes complete. The full check runs Chrome, vision and callback serially. A successful proof that ages out during a later check is refreshed once. The built-in Chrome and vision adapters allow at most 120 seconds each.

The research service writes one JSON `vision_probe` line to stderr for each built-in image challenge, including repeated failures. Use its UTC completion time to correlate with `research-service.stderr.log`. This preflight can run before a task is claimed. It does not measure candidate image scoring.

- `process_timeout` means the CLI exceeded `timeout_ms`. Compare `process_ms` with total `elapsed_ms`. The last 64 KiB of stdout provide the last recognized progress event and error/reconnect counts when available. A missing event does not establish where execution stopped.
- `process_exit` reports a nonzero exit code. `answer_*` indicates a missing, unreadable, invalid or mismatched answer. Only the original exact six-color match passes. Raw output, challenge, answer and credentials are excluded from diagnostics.
- A failed or refreshed check produces `research_probe_round` with per-adapter durations. `overrun` marks the outer duration limit, which includes setup and cleanup. `expired` marks aged proofs, measured by `age_ms` against `max_age_ms`. Round 2 checks only expired proofs.

All probe executables must be trusted real adapters. These parameters alone cannot establish readiness. The separate Worker thread continues handling existing leases while probes run; new claims stay gated.

`OPTIMIZATION_USE_LIVE_ADAPTERS=1` opts into the built-in Chrome receipt probe, randomized multimodal image-input probe, and disposable authenticated callback transport probe. The parent service uses its configured real Odoo credential; it is not passed to the Codex probes. A successful disposable transport roundtrip does not establish business artifact upload, lease-fenced checkpoint, or completion capability. Configure `OPTIMIZATION_PROBE_CASE_ID` as an explicit positive case ID in an authorized company. The callback readiness check requires both the transport roundtrip and an artifact ORM write/read rollback for that case; Odoo checks the worker role and case/company authorization. Its evidence explicitly sets `task_completion_verified` to false, so readiness means only that these preflight checks passed, not that the task completion flow has been verified. Without a case ID, the callback check fails closed. This integration remains disabled unless explicitly configured and deployed. Successful checks are cached per process for a configurable maximum of 30 seconds (`OPTIMIZATION_PROBE_CACHE_TTL`, default 30) and never past the oldest evidence expiry; concurrent callers share one check, and process restart clears the cache.

`probe_diagnostics(client, nonce, case_id)` combines the disposable transport probe with an explicitly authorized case's `artifact-rollback` probe. The latter creates a small JSON artifact and a tiny binary artifact inside an Odoo savepoint, forces a database readback and digest check, then deliberately rolls back before returning. It leaves no artifact records; database sequences can advance. It proves the currently authorized worker could execute the artifact ORM operations inside that transaction, not that a separate HTTP artifact upload, durable commit, task checkpoint, or task completion would succeed. Its `task_completion_verified` remains false and it is not wired to claim readiness.

When the worker has no active lease, queue polling uses `OPTIMIZATION_IDLE_POLL_SECONDS` (default 60 seconds; range 5–300). The service does not probe the executor for dispatch unless a research host request is pending; a newly queued task may therefore wait up to the idle polling interval before discovery. Active leases retain the normal five-second polling and heartbeat cycle. Each new claim and actual dispatch still requires fresh capability evidence.

Before a new claim, the worker calls the authenticated read-only research queue precheck. It returns only `claimable`, never task IDs or product data. It considers authorized companies, queued work and expired running leases, and excludes archived cases, unmet dependencies and unresolved external requests. Empty or unavailable precheck results skip browser/vision probes and claims. The result is advisory: queue state can change, so the worker still performs the normal atomic claim and lease fencing after capability checks. An existing locally journaled lease continues its heartbeat and recovery independently of the queue precheck.

Collector evidence may include `observed_at` on each `details` item. It must be an ISO-8601 datetime with an explicit timezone and cannot be later than the outer `submit.observed_at`, which is the actual batch evidence observation time. Each supplied detail time is normalized to UTC in its candidate result and marked `observation_time_scope: detail`. Older evidence without that field remains compatible: the candidate retains the batch timestamp and is explicitly marked `observation_time_scope: batch`; do not present it as an independently observed detail time. The source evidence JSON retains the original per-detail timestamp for audit. Company library payloads retain this scope under `research_candidate`.

Each Dispatcher invocation configures a fresh, randomly named Codex permission profile extending `:read-only`, with a writable request-specific temporary directory, a network-proxied allowlist containing only that request's Unix socket, and shell read denial for the workspace `.local` directory plus selected known credential paths. It does not use `danger-full-access`. This constrains sandboxed shell commands only: MCP, browser and computer-use have independent permissions, same-user processes may read files outside this sandbox, and the deny list cannot cover unknown credential locations. The exact profile must be tested on the target Codex version and configuration; legacy `sandbox_mode` or managed policy may take precedence. Never rely on prompt wording as a credential boundary.

## Plan schema and safe validation feedback

`plan` 的 `data` 必须恰好包含 `platform`、`queries`、`category`、`result_limit`、`source_artifact_id`、`viewed_source_sha256`、`visual_profile`。`category` 是内部 category code（如 `dress`、`womens_pants_set`），并且与 `visual_profile.category_code` 一致；不得填写 `vestido` 或其他翻译。以下示例展示字段结构，源图 ID、SHA256、平台和数量必须取自本次任务，不得照抄。视觉属性必须依据实际观察：

```json
{
  "platform": "mercado-libre-mx",
  "queries": ["vestido fiesta", "vestido fiesta encaje botones", "vestido fiesta romántico"],
  "category": "dress",
  "result_limit": 10,
  "source_artifact_id": "222",
  "viewed_source_sha256": "bc44049920df9d5c511855581c1d59c03a1d7da1fcb3963e8c8389a0dd67ada3",
  "visual_profile": {
    "category_code": "dress", "category": "vestido", "subtype": "vestido fiesta",
    "silhouette": "falda de corte A", "fit": "entallado en cintura y falda amplia", "color": "rosa",
    "style_codes": ["party", "romantic"], "style": ["fiesta", "romántico"],
    "selling_point_codes": ["shirt_collar", "short_sleeve", "button_front", "lace", "belted", "a_line"],
    "selling_points": ["cuello camisero", "manga corta", "botones frontales", "encaje", "con cinturón", "corte A"],
    "construction": ["encaje", "manga corta", "botones frontales"],
    "defining_features": ["cuello camisero", "falda amplia", "cinturón"], "exclusions": ["pantalones"],
    "scene_codes": ["semiformal_event"], "use_scene": ["evento semiformal"], "query_language": "es-MX",
    "query_seeds": ["vestido fiesta", "vestido fiesta encaje botones", "vestido fiesta romántico"]
  }
}
```

`queries` 必须与 `visual_profile.query_seeds` 完全相同且顺序一致：第 1 条为具体服装子类，避免 `vestido` 等泛词；第 2 条体现廓形、构造或卖点；第 3 条体现风格或使用场景。三条均不能包含颜色或尺码。`style_codes`/`style`、`selling_point_codes`/`selling_points`、`scene_codes`/`use_scene` 按平台语言严格对应，完整枚举和映射见 `visual_profile.py`。墨西哥站为 `es-MX`，SHEIN US 为 `en-US`。

新建 Mercado Libre 任务可在上述 plan 额外增加 `"strategy":"staged-v1"`；已绑定的历史计划保持原样。`binding_status.collection_stage` 返回当前阶段及 `review`、`search` 或 `finish`。需要扩展时，根据已观察到的商品生成 1–3 条不同且不含颜色、尺码的西语搜索词，以 `{"operation":"seal_expansion","data":{"queries":[...]}}` 提交；只有当前任务、租约与浏览器守护有效且前两个候选阶段已完成时才会接受。确认后按 `binding_status.queries` 的顺序在原标签采集，重新打开采集器并恢复检查点。达到目标、候选或时间预算后提交真实证据，不能编造销量或候选。搜索与详情请求在途时先完成当前步骤；已确认搜索、详情和扩展词可在授权的新租约中重新核验并恢复。

Plan 格式或验证失败会返回固定的 `invalid_plan` 指引，不包含服务内部错误或凭证。若原计划尚未绑定，可以根据该提示修正后重新提交；已绑定的计划不可更改。其他类型的回传失败仍仅返回 `accepted: false`，提交结果不确定时必须对账，不能重传。

固定 `invalid_plan` 仅针对提交前可检查的纯输入格式；租约、来源绑定、服务端校验及其他执行异常统一返回 `accepted: false`，不得据此判断是格式错误或重复提交安全。

### SHEIN 衬衫式连衣裙搜索 v4

正式 launchd 研究服务启用 `OPTIMIZATION_RESEARCH_SCOPED=1` 时默认传入
`SHEIN_DRESS_V4_SNAPSHOTS=all`。仅对新封存的 SHEIN US 完整首页分轮直采、
原图有衬衫领或前排扣证据的连衣裙生效。直接启动 research_service 时需显式传入该变量。
在 launchd 的 EnvironmentVariables 中可用逗号分隔的正整数快照 ID 限定范围，
用 `off` 关闭。空值或格式错误也关闭。修改后在空闲时重新加载服务定义。
检查 `suggestion_selection.search_term_version` 和 `research_meta` 的输入摘要及拒绝计数。
过滤规则第 2 版允许已核实的原图长度补充英文描述中遗漏的裙长，遇到矛盾或不确定信息即舍弃。
花卉图案需要原图事实和英文描述共同支持。组合只使用通过筛选的研究词所覆盖的属性。
有效研究词不足时 v2 的 research_fallback 为 insufficient_supported_terms。

按现有回执调用 seal_suggestions，plan.queries 保持返回的三个原文和顺序。无下拉联想可记录
suggestions_unavailable，浏览器失联、验证码和页面故障仍按 page_blocked 协议处理。
search_next 决定下一词。禁止手工追加属性、跳过首页、复用其他任务的读图证据。
内层 audit.origin 区分 observed、keyword、combined、relaxed，外层只将实际读取的原文记为
platform_suggestion。回滚时显式设为 `off`，等待空闲再重载，保留已封存计划及其证据和恢复能力。

### 只读逐词报告与盲评

从项目根目录执行以下命令。未执行的计划词标记为 not_run。每件商品按首次出现归属。

```bash
TASK_ID=834 .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http < deploy/mercado/scripts/report_home_search_terms.py
```

同一命令前加 BLIND_EXPORT=1 仅输出打乱词序的匿名样本。每个完成的首页最多 10 件。
本地保存 JSON 数组，填写每条 label 为 same、different 或 unknown。改用
BLIND_LABELS=/本地路径/labels.json 读取，输出含初始三词加权同款率、每页同款估计数和标签的内部报告。
同图同商品可共用判定。结果仅供人工评审。用 REVIEW_REPORTS=/路径/a.json:/路径/b.json
读取多份已标注的报告，计算可比较扩展位置的建议顺序，首三词与末词保持原位。
只传同一试验组、同站点、同视觉版本的完整任务报告。缺少证据或样本不够时勿据此推广。

### shein-ranked-v1

若 submit_staged 回执同时包含 accepted=true 和 complete=true，最终轮已完成，立即结束。此时不要再调用 binding_status、finish 或继续搜索。仅有 accepted=true 时继续按图库协议处理。

仅在 SHEIN US 单件连衣裙确认后，在 plan.data 添加 ranked_source，和候选 features 均为同一结构。所有键必填，无法观察填 null，不能从标题补全。category=dress，garment_kind=single_dress（多件填 set）。其余键和允许值如下。
- category　dress top skirt pants shorts set jumpsuit coat
- garment_kind　single_dress set multiple
- silhouette　a_line straight sheath fit_and_flare bodycon mermaid empire wrap shift trapeze
- fit　regular fitted loose relaxed oversized slim
- collar　shirt_collar v_neck round_neck square_neck sweetheart halter off_shoulder boat_neck high_neck strapless scoop
- length　mini knee midi long
- sleeve_length　sleeveless short half three_quarter long
- sleeve_shape　none puff bell straight fitted flutter bishop balloon cap batwing
- closure　button_front zip pullover wrap tie
- texture　lace smooth ribbed pleated knitted satin textured denim mesh
- cutout　yes no
- belt　none tie buckle chain
- waist　high natural low dropped elastic defined loose empire
- pattern　solid floral striped polka_dot plaid animal geometric abstract printed
- decoration　none ruffle bow embroidery sequin button lace fringe bead
- style　romantic casual formal elegant boho vintage sporty sexy minimalist street preppy

仅当 search_next 或分片保存返回 visual_batch 时，调用 visual_batch_next({})，在同一次判断中查看源图和每个 path，按各自 identity 独立记录。visual_batch_save 提交 batch_id 和 items，保留每件 identity、receipt_id、photo_sha256、submission_id，去掉 path，加入 features 对象和 differences 可见差异字符串数组，禁止填分。按 next_stage 再取批次或 search_next。超时先核对状态。round_end 遵守上方 round_submission 分流规则。不能用旧版逐件回执或提前下载图库。

若返回 sort_code，核对 SHEIN 0.10.14、marker-sort-v1。先核实标题、词和首页，由 Codex 操作原生排序。确认选中值及列表稳定后才设置 Worker 返回的标记，打开扩展并单击采集。每词串行完成 Most Popular 和 Top Rated。收到前一页终包确认后才进入下一页。排序不设独立倒计时，计入任务总预算。新绑定 SHEIN 任务 55 分钟停止新轮次或评分批次，60 分钟总预算。历史 SHEIN 排序任务不再恢复。

#### 试运行与验收

快照的 homepage_selection.profiles 仅启用列出的模板。对照 design_profile.primary.category 选择模板，按下面的键完整提交 ranked_source 和每一件 features。原图和候选必须分别观察，未知填 null，明确没有用允许的 none，不补猜。禁用模板按原流程。
- SHEIN 视觉模式的 shortlist.set_rules=shein-set-v1 优先于以下旧模板的长度要求。套装原图和候选均忽略袖长，裙套装同时忽略裙长，相关字段填 null。保留裙型、裤长、裤型。visual_batch_next 的 visual.rules 仅供读取，visual_batch_save 的 data 只含 batch_id 和 items。按候选实际组成填写 features.category，确认女装上衣与半身裙、长裤、短裤组成套装时分别填 womens_skirt_set、womens_pants_set、womens_shorts_set，不用通用 set，不照抄原图。单品按实际填，组成不明填 null，件数独立观察。单件裙及无此标识的任务沿用原规则。
- womens_pants_set、womens_shorts_set 对应 pants_set.v1。category、piece_count（one/two/three）、top_type（top/shirt/blouse/vest）、bottom_type（pants/shorts/skirt）、top_length（cropped/regular/long/tunic）、top_shape、collar、sleeve_length、pants_shape、pants_length（short/knee/cropped/ankle/long）、waist、texture、pattern、style。
- womens_skirt_set 对应 skirt_set.v1。把裤型和裤长两项换为 skirt_shape 和 skirt_length（mini/knee/midi/long）。长短需独立判断。
- SHEIN 快速采集与视觉相似度筛选中，裙装、长裤和短裤套装若无法确认件数，原图 ranked_source.piece_count 和候选 features.piece_count 分别按实际观察填 null，保留未知并继续采集。明确为 one 或 three 时拦截。仍须独立核对上下装类型、长度等特征。
- top、blouse、shirt、vest 对应 top.v1。category、silhouette、collar、sleeve_length、sleeve_shape、top_length、closure、texture、pattern、style。
- pants、shorts、skirt 对应 bottom.v1。category、bottom_shape、bottom_length、waist、fit、closure、texture、pattern、style。下装使用对应的裤型裤长或裙型裙长取值。
- 版型和其他共用键参考单件裙词表。裤型用 wide_leg/straight/skinny/tapered/flared/bootcut/cargo/palazzo/jogger/loose/fitted。裙型用 a_line/pencil/straight/pleated/flared/mermaid/wrap/bodycon。

新快照 homepage_selection.version 为 homepage-visual-v1 时按封存模板提供 ranked_source。单件裙沿用 shein-ranked-v1 特征枚举。美客多墨西哥站沿用已封存西语搜索词，每词只采默认排序完整首页，不切换 SHEIN 排序。中断保留锚点，部分页面不能评分。SHEIN 每词只按 Worker 指令先 Most Popular、后 Top Rated，各采第 1 页，确认切换及刷新。不得采 Recommend。每次保存后按 Worker 返回的阶段继续。收到 paused 或 reconcile 时停止写入。

若 shortlist.version 为 global-pool-v2，单件裙、裤装套装和裙装套装必须在 profiles 名单内。按词依次保存首页证据，未满 50 件继续下一词。返回 visual_batch 后按 visual_batch_next/save 每批只核对一件，全部处理后由 Worker 统一提交。缺项只补原商品，禁止临时加词、提前入库或自行打开详情。按 gallery_step 依次处理，未知回执先对账。

以下为历史试点配置。三个环境变量仅由 scoped research launchd 传递，生成 plist 时提供，更新服务前检查实际的 EnvironmentVariables。旧任务跟随已绑定策略。仅在测试库按快照名单设置 SHEIN_RANKED_SNAPSHOTS，例如 12,14。首轮 SHEIN_RANKED_BATCH=1、SHEIN_RANKED_SORTS=single。批量独立验收后再设 5，三排序需另行确认 0.5.0 扩展、真实菜单及刷新信号，再设 triple。

在仓库根目录运行以下命令。首条只读打开指定的采集账本，导入 ID 文件是已确认的 SHEIN 商品 ID 字符串数组。没有回执时省略 --imported，结果为 null。各排序按首次有效卡片归因，overlap 按同词已采排序计算，不相加。unavailable 和未执行均不视为零产出。

```bash
export PYTHONPATH=deploy/mercado
.venv/bin/python deploy/mercado/scripts/report_ranked_dresses.py --ledger "$LEDGER" --scope "$REQUEST" "$PLAN" "$EPOCH" --imported imported.json
.venv/bin/python deploy/mercado/scripts/report_ranked_dresses.py --baseline baseline.json --trial trial.json
```

对照文件均为 JSON 数组。每款一行，style 为匿名款号，input_hash 为同一原图、词表和卡片集的摘要，k 为名额，qualified 为合格数，selected 为入选数，hits 为人工认可数，elapsed 为总秒数。可附 rounds、eligibility（以商品 ID 为键、是否合格为布尔值）、seconds_per_item（耗时数组，批次采用总耗时除以当批件数，每件记一次）。未跑填 {"style":"A","executed":false}。缺标签省略 hits。零入选单列。两组摘要含各自已执行项，仅当 comparable 为真且标注完整时作同输入比较。报告不自动开闸。

至少 5 款、100 件同输入样本，人工盲标，分歧复核。先比旧方案与单件，再比单件与批量。要求按款平均前 K 认可率至少 85% 且不低于基线，每款入选数至少为旧合格数与 K 中的较小者。硬冲突、重复入库、串图或跨任务引用均应为零。批量须实测六图，全部样本可配对，资格一致率至少 95%，每件中位耗时降低至少 25%。三排序另做同词对照，检查分排序边际合格量、端到端时间、每分钟认可数，无收益维持单排序。

#### 暂停与回退

达到时间预算后在安全边界暂停，先查原任务回执，工作台恢复原任务只追加 5 分钟图库预算。结果未知时禁止直接跳过。发生串图、越权、重复导入或恢复异常时将 SHEIN_RANKED_SNAPSHOTS 设为 off，检查 scoped Worker 生效环境。仅性能问题可先改回 1 或 single。保留 V4、在途租约、数据和新旧读取代码，核对未知回执，等待完成或明确暂停后再降级。部署顺序为备份、Odoo 与前端、扩展、空闲 Worker，须单独获准。
批量缩略图若两次均无法取得，系统仅排除该件。visual_batch_next 返回 items 为空且 next_stage 为 search_next 时，直接回到 search_next，不提交空批次。

### V5 title-rank-v1 / fill-to-k-v1

For snapshots with this policy use only the worker's sealed queue. Finish both SHEIN first pages
(Most Popular, then Top Rated) or the default Mercado first page before any scoring.
Never change sort, add a page, hand-pick replacements or infer a score from the title.
The worker allocates 8 title + 2 page slots per SHEIN sort, or 16 + 4 on Mercado.
Submit a visual receipt for each requested identity. Only the worker may advance
a round or offer lower-scoring eligible reserves after the last term.

## 最终排名的封存与恢复

两个站点的 card-only-v1、proof_version 2 择优任务在最终首页证据登记后，通过
`ranked-gallery/checkpoint` 核对并封存评分。非最终轮次仍走原搜索交接。服务端按
事件顺序重放已入库及已登记的失败。新请求只在 `ranked-gallery/handoff` 核验通过、
预算及本地回执提交后才可调度。交接键可重放，旧请求及图库保持原样。

- `rank_order_conflict` 表示名额或原顺序校验失败。任务显示 `ranked_import_conflict`。
- `ranked_receipt_unknown` 表示发送结果仍不明确。先查原回执。不得用新请求绕过不确定的写入。
- `ranked_transfer_blocked` 表示原始来源、授权或回执无法核对。核查任务、快照和各轮已确认记录。
- `ranked_budget_exhausted` 需操作员批准追加时间。保留累计耗时。图库恢复每次授权只增加五分钟有效时间。

在正式工作树以运行服务的本地账户预演。脚本针对已定位的两份最终排名冲突，
拒绝仍在执行写入的任务。日志及报告不输出凭据、响应正文或图片地址。

```bash
export PYTHONPATH="$PWD/deploy/mercado"
.venv/bin/python -m scripts.report_gallery_diagnostics 881 --epoch 5
.venv/bin/python -m scripts.reconcile_ranked_gallery --runtime-root "$PWD" --task 881 --snapshot 500 --dry-run
```

收到追加一次五分钟的授权后才在预演命令中加 `--grant-five-minutes`。先部署 Web，
再启动 Worker 让旧请求转为等待。等待状态下重新预演，核查正式回执、跳过记录和下一件。
只对最新 ready 报告，把预演参数中的 `--dry-run` 换成 `--apply --expect-digest "$PLAN_DIGEST"`，
其余参数不变。申请通过本机 Odoo 管理环境调用私有业务方法，锁内复查后排队原单。
原授权只对下一轮生效。出现新事件必须重新核算。等待、过期、缺图和部分入库均不得当成完成。

若出现错单、重复写入或授权不符，先停止研究调度，再核查未决请求和正式回执。
保留事件、文件和账本。按发布清单回退兼容的代码提交，先恢复 Web。旧版不理解交接
事件或缺少限次保护时保持 Worker 停机，修正后再启用。不要回滚数据库。

若服务端已确认交接而本地候选复制中断，先确认交接键、原请求和预算相符。修复原因后
通过“恢复”继续原轮次。仅已授权且服务端有同一交接回执的请求可重放。重放按原始发现
顺序复制候选，不额外追加时间。没有对应回执时保持暂停，需单独核查。

### SHEIN 首页恢复

最新 search_next 指定首页排序、相同的非零 start_batch 和 batch_index 及锚点时，Worker 已确认此前批次。核对原标签、标题和排序后设置本轮标记，再打开扩展查询本轮状态。无标记的弹窗无法证明旧轮次是否暂停。
核对当前轮次就绪、未运行、计数与起始批号一致且没有待交文件或未决操作后，从锚点启动一次。同轮分片先对账，点击或写入结果未知仅查状态和文件，禁止重启。
仅当明确 sort_receiver_missing、本轮未启动、无未决回执且唯一原结果页可核实时，允许刷新一次。重新核对标题、词、首页、排序和标记。仍有异常则停止。

### SHEIN 原生排序

仅在 SHEIN_VISUAL_NATIVE_SORT=1 时开始。核实页面后报告 sort_page_ready，已选中不点，已展开跳过触发器。

优先通过最新 getAXState 定位唯一、可见、可用的 Sort By 控件，点击一次后重新检查。仅当点击成功但只获焦，菜单稳定关闭且焦点仍在同一 Sort By 选择控件时，按一次空格。组合框显示 settable 且值为排序项时可以操作，焦点在文本编辑框或状态不明时禁止按键。重新确认关联菜单中唯一、完整匹配目标的可见选项，最多点击一次。动作报错或结果未知，禁止改用其他方式重试。

控件树信息不全时单独执行 `await app.getScreenshot()`，仅在实际看到当前窗口清晰新图后用原图定位。焦点、窗口、页面变化后不复用旧图或控件编号。证据冲突、遮挡或用户干预时停止。禁止保存定位图、坐标或控件树。核对已选值、列表刷新和稳定状态，确认后报告 sort_value_checked。仅替换原网址片段为 step.fragment，重新核对后打开扩展。

每一步按任务提示输出独立的 `SHEIN_SORT:` 标记。工具返回、图像解码、模型看见图片、定位按钮、实际点击、展开菜单和扩展验证分别记录。没有观察结果的步骤保持未知。点击回执不能证明菜单已展开。菜单展开也不能证明排序已切换。

缺少可靠定位报 sort_native_unavailable，菜单未展开报 sort_native_menu_unopened，值不匹配报 sort_unconfirmed，未刷新报 sort_refresh_unconfirmed，标记不符报 term_marker_mismatch。只有无在途写入时才登记暂停。

### SHEIN quick gallery resume

The host selects the protocol from the signed task scope and its local
OPTIMIZATION_SHEIN_GALLERY_MODE setting. In compact mode, after search or on
resume, request binding_status and use only binding.gallery_step. For manifest,
use gallery_url including the original variant and marker. Use detail_url only
if gallery_url is absent. For image send only identity and zero-based order
via direct_gallery_image. For reconcile_image reconcile the original order with
artifact_id null. The host retains source URLs, receipts and ranked candidates.
Reject stale steps and read status again before acting on a different product.

In worker mode a successfully submitted manifest hands all image operations
to the host. When binding.gallery_step.stage is worker, use --operation
gallery_advance with no data. This advances at most the current product,
including receipt lookup, import and eligible finalization. On accepted=true
read gallery.stage. Stop on complete, paused or prepared. Otherwise read
binding_status before continuing. Never submit individual images in this mode.
If a response is lost, query the durable step before any further action.

In worker mode the earlier exit-after-failure instructions apply only to
legacy/compact invocations. For a fresh verified single-product gallery
failure use --gallery-unavailable IDENTITY --attempt-id ATTEMPT. Copy both
values from the current binding.gallery_step. Re-read binding_status on retry
or skipped in the same session. A retry requires a new extension read of the
same variant. A skipped item hands control back to the ranked queue. The
server and Worker deduplicate by identity and attempt. Pending failure
acknowledgements are settled with that exact attempt before any new read.
Authentication, browser and transport errors never consume an item attempt.

### Rollout and measurement

On the scoped research launch agent only, set OPTIMIZATION_SHEIN_GALLERY_MODE
to legacy, compact or worker. Missing and invalid values select legacy. Change
at an idle task boundary only. Drain unknown uploads, imports and any
gallery_failure_intent before rolling back binaries. Do not reset host records.
The scoped gallery diagnostic report includes invocation_usage for one
request. Cached input is already included in input. Missing usage is unknown.
Compare equal targets and similar failure rates, including all leases.

### SHEIN quick worker_auto

This mode applies to ranked text_sales card-only SHEIN US tasks with host-side
item import. Other modes keep their existing contracts. End search after the
confirmed round_submission=gallery (or equivalent committed gallery handoff).
A new browser invocation handles at most one product. Query binding_status,
verify that item's variant and ordered photos, and submit direct_gallery_manifest.
On accepted=true exit immediately. On lost response check binding_status at
most once and exit without repeating the write. A worker stage hands control
back to the host. Never submit manual images, finish, advance or wait for uploads.
Only a confirmed retry permits another extension read of the same product,
with its new attempt_id. Exit on skipped. Report login, verification or browser
interruptions through the existing blocked handlers, never as missing galleries.

In worker_auto, verify the exact completed download in Chrome before calling
`--gallery-export 'BASENAME'`. This checks the live manifest step and reads
only that regular file under ~/Downloads. Chrome suffixes such as " (12)"
are valid. Freshness and suffixes alone never establish provenance. The bridge
still validates the original observation, item, variant and ordered photos.

Enable worker_auto only in the scoped research host. All matching SHEIN US
text_sales tasks on this host share the mode. After search and after each
durably accepted manifest the browser invocation ends. Only the local loop
advances transfers, readbacks, imports and finalization. Keep worker available
for rollback after pending writes have been reconciled.

Use scripts/report_gallery_diagnostics.py TASK --all-epochs from the
deployment directory with --directory pointing to the scoped journal directory.
Input includes cached tokens. When incomplete is true the total is a lower
bound and per-item cost is suppressed. Intervals in milliseconds overlap
and must not be added together.
