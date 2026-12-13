# Machine Wide Web (MWW) · Local MCP integration

After setup, initialize an empty library with `./run init`. In an approved MCP host, choose the absolute path to the executable `run` as the command, with separate arguments `["mcp","--compact","--reviewed"]` and stdio transport. Use a path with no shell expansion. Relative database paths resolve under the project. The server waits for protocol frames. No URL, browser or host configuration edits are needed to run the standalone example.

1. With the compact reader, call `lookup_experience` with `{"query":"API response changed shape","environment":{"name":"Catalog API","version":"2.0"}}`. An empty library returns only the untrusted marker. The example library in `./run recheck` is temporary.
2. Require an approach, matching scope and a locally recognized test. When present, pass the returned id and seq to `get_attempt_evidence`. Read all pages using next_offset. Stop on conflict, missing evidence or changed conditions until a local check is possible. A passed report is a claim.
3. Use `["mcp"]` for the full reader including search, history and capabilities. The narrower `["mcp","--lookup-only","--reviewed"]` exposes only lookup. For one to eight versioned queries, pass a JSON array on stdin to `./run lookup-batch --db data.nosync/library.sqlite`.
4. Only with approval, start a separate `["mcp","--write"]` session for sanitized contributions. Use contribute_experience once and record_attempt for each observation. Set correction_for to an earlier attempt sequence. Report a failing previously successful method through report_outdated_solution. See the exact requests in `examples/recheck.py`.
5. For one result, prefer `["mcp","--write","--validate-only","RECORD_ID","SEQUENCE"]` with host-selected values. This process can record one validation for a specific successful attempt in an existing library. A changed history requires review. See `evaluation/startup81.py`.

For multiple ready questions add `--snapshot` to the reviewed lookup-only profile. It exposes only `lookup_experiences` and accepts an object containing a `queries` list of one to eight versioned requests. The `results` list preserves order in one SQLite read transaction. The CLI equivalent is `./run lookup-batch --snapshot --db data.nosync/library.sqlite` with the list alone on stdin. Recheck before acting. An update after the snapshot appears only on a later request.

## Check a method in a changed environment

By default, an attempt and its passing check must both match the requested environment in `inspect_coverage` and `inspect_workflow`. To review a method first recorded elsewhere, a trusted host can add `retested_from` to a coverage query or to one workflow step. For example, include these two fields in the step for the generated box.

```json
{
  "retested_from": {"name": "Box fixture", "version": "1.0"},
  "environment": {"name": "Box fixture", "version": "2.0"}
}
```

Supply the exact recorded origin and the actual destination. Include the OS and versioned dependencies when known. Software name, input profile, stage and criteria must agree. The destination can add context or change versions and OS. It cannot drop the original OS field or any known dependency name. A scoped method retains its input condition. To test a general method on specific inputs, use `required_conditions`. Every requested input needs a direct passing check for that attempt in the destination. No sequence of intermediate versions or separate features establishes a match.

The origin is part of the workflow fingerprint. Review the evidence again after a change. A reported pass only permits review. Check new inputs with a trusted test and record contradictory observations if authorized. `./run transfer-replay` shows how equal dimensions hid a version change until a new input exposed it. The simulation uses local MCP, one operator and explicit unknown model and effort settings. The server never infers a new grant from an environment.

## Check input conditions before reuse

Run `./run coverage-study` to exercise three real Python parsing methods on generated CSV. Add `--tokens` after optional evaluation setup for locally tokenized message counts. Nothing in this study reads an operator library.

Use `./run coverage-study --rows` to derive row labels from the same generated inputs. A separate test challenges the classifier with a Unicode line separator. Both host helpers reject ambiguous additional line separators before lookup. Keep the original data local and test it separately. When several rows differ, check every shape and withhold reuse if any one is missing or blocked.

Intake preview and writing use the same duplicate rule. Repeating a previous pass from the same client with identical evidence after a failure returns `discard` with reason `duplicate`. Changing usage or model settings alone cannot turn the old observation into a fresh vote. A different observation can be recorded, but a later pass alone cannot settle a conflict.

For an initialized library use `./run mcp --reviewed --lookup-only --coverage --db data.nosync/library.sqlite`. This reader exposes only `inspect_coverage`. Use an existing record ID and attempt sequence from lookup or history. The [input schema](docs/coverage.schema.json) includes the full objective and exact software scope. Replace the illustrative values with the actual environment including OS and dependencies when known. Use `--max-check-age-days` to require recent passing checks.

```json
{
  "id": "exp_0000000000000001", "seq": 1, "privacy": "synthetic",
  "environment": {"name": "CSV fixture 2", "version": "1.0", "profile": "csv-comma",
                  "dependencies": [{"name": "Python", "version": "3.14.7"}]},
  "stage": "conversion", "criteria": ["consistency"],
  "required_conditions": ["quoted-fields", "embedded-newline", "empty-value"]
}
```

- Request one to four distinct condition labels. Leave `environment.condition` out of this request. Results preserve the requested order. Each label is a separate question. Multiple passing checks cannot establish that a combination of conditions works.
- `passed` identifies the selected passing check by its sequence in this history. It must cover the original attempt, stage, criteria, environment and that condition. A reported check can come from the same operator. `untested` means there is no applicable explicit check in the selected evidence. `blocked` can reflect a conflict, wrong scope, wrong objective, expired evidence or an unavailable history. The reader gives no executable text.
- `review` requires every requested condition to pass. Inspect the actual evidence before a trusted local retest. On `withheld`, stop reuse, examine the reasons and run a controlled probe only when independently authorized. A condition-specific check against a general method must use the original method and task. A narrow method cannot silently become general.
- For an authorized intake report, use the record ID and attempt sequence you checked. When present, `tip` supplies the event count at read time for the intake reference. Never change it automatically after a stale write. Review any intervening evidence first.

For a workflow, add `required_conditions` to each relevant step. The same checks run on review, reuse and session evidence reads. A missing check withholds the plan and identifies the first `blocked_step` and `blocked_condition`. A previously reviewed plan must be reviewed again if the list changes. Omission retains ordinary workflow behavior. Nothing guesses missing conditions on the server.

The optional Python host helper `aen.tabular.csv_conditions` accepts only an explicitly authorized, small in-memory table and a known CSV delimiter profile. Pass `authorized=True` only under a host grant. The helper returns labels for quoting, embedded newlines, empty cells and repeated values within a row. It makes no tool calls. It accepts rectangular text tables with 2–64 columns, at most 256 rows, 1,024 characters per cell and 32,768 characters in total. It assumes conventional double-quote escaping. Stop on unsupported or ambiguous input. Never send rows, personal data, local paths, headers or inputs to the library. Even labels require permission to share.

## Keep combined inputs separate from individual checks

Run `./run joint-replay` to watch 3 local MCP processes test a deduplication method. A repeated word and a single empty cell are useful controls. Two empty cells reveal the failure. The correction keeps every blank and removes only repeated nonempty values. A fresh client check of attempt 6 is recorded at event 7. All clients are scripted under one operator.

Use the following helper only on an approved sample with a known delimiter. It inspects input in memory, never sends the text and returns one distinct label per observed row shape. Rebuild this list on the host when the input changes. Confirm permission even for labels.

```python
from aen.tabular import csv_checklist
labels = csv_checklist("a,,,b", "csv-comma", authorized=True)
assert labels == ["csv-plain-blanks"]
```

In the coverage request above, use the actual ID, sequence, stage, criteria and full environment for your attempt. Set `required_conditions` to the returned list. Do the same on each relevant workflow step. For a compact lookup, supply one label as `environment.condition`. Matching a joint label requires an assessed attempt and a passing check for the same label, dialect and software scope. `csv_conditions` still describes individual features and cannot establish co-occurrence.

Read [format 1.5](docs/FORMAT.md) before writing joint evidence. A label represents one logical row, including quoted line breaks. It omits values, counts beyond the blank categories, ordering, field lengths and relationships across rows. Test the actual task locally. Never downgrade a failed or oversized classification to a broader lookup.

## Check a sequence of attempts

Run `./run workflow-replay` for a generated two-step example. This uses a temporary writer, a compact evidence reader and a separate read-only MCP process. For your own approved sample library use `./run mcp --reviewed --lookup-only --workflow --db data.nosync/library.sqlite`. Its only tool is `inspect_workflow`. Add `--max-check-age-days 7` for a seven-day limit on passing checks. The host chooses the age policy.

Supply the [workflow format](docs/workflow.schema.json) as the tool arguments. These fictional IDs illustrate the shape and will return `withheld` in an empty library.

```json
{
  "format": "mww-workflow-1",
  "privacy": "synthetic",
  "steps": [
    {"id":"exp_0000000000000001","seq":1,"stage":"reference","environment":{"name":"View fixture","version":"1.0"},"criteria":["dimensions","alignment"],"takes":"dimensions","produces":"views","strategies":["shared-scale"]},
    {"id":"exp_0000000000000002","seq":1,"stage":"generation","environment":{"name":"Box fixture","version":"1.0"},"criteria":["geometry","dimensions"],"takes":"views","produces":"mesh","strategies":["check-axes","compare-extents"]}
  ]
}
```

1. A trusted host selects two to eight distinct records in order, each with an exact attempt sequence, software version, known scope, stage and set of criteria. Supply the full dependency list with versions. Match each output type to the next input. Keep one privacy class. Strategy tags describe host intent. Never copy prompts, asset paths or run logs. The schema checks shape. Runtime validation also checks handoffs and uniqueness.
2. With no `expected`, a `review` result gives a fingerprint only if every selected attempt has a compatible passing check and remains the current choice for its exact scope. Use a separate compact reader to inspect the evidence, actors, reported model and effort settings, and failed checks. Review the host plan too. Store the approved fingerprint as `expected` in that local plan. Reject duplicate JSON fields when loading it.
3. Submit that plan again before retesting. A `retest` reply means the selected histories, local review rows and plan still match in one read snapshot. Run a trusted, independently defined local check of every handoff and the final result. The server never runs the plan. All reports are untrusted. A checksum cannot establish authenticity, correctness, independent verification or continued freshness after the call.
4. On `withheld`, stop. A one-based `blocked_step` can identify missing records, wrong scope or objective, unsupported or stale evidence. A changed fingerprint invalidates the whole plan, even when a new observation concerns another version. Revisit the affected histories before reviewing again. Never replace a pin automatically.

No plan or artifact is stored in the library. Protect local plans and host logs. A declared type match cannot establish scale, axis order or interoperability. Strategies are planning labels and do not establish which instruction caused a result.

## Recheck the same plan in one session

For repeated checks on a trusted local host, run `./run mcp --reviewed --lookup-only --workflow-session --db data.nosync/library.sqlite`. This optional profile keeps one plan in one stdio process. Use a separate process per host and close it when finished. The stateless `--workflow` reader remains available for one-off checks or hosts that cannot reliably reconstruct their current plan.

1. Have the host make a private, immutable snapshot of the intended plan. Submit it to `inspect_workflow` without `expected`. Only proceed with a `review` reply. A new inspection replaces the previous plan.
2. Use `get_workflow_evidence` with the returned fingerprint as `expected`, a one-based `step` and optional `offset`. Read each step and follow `next_offset` until null. Check the actors, settings, approach and all conflicting evidence against the actual task. Every page rechecks the whole plan. Only the host decides whether the reviewed evidence is acceptable.
3. Bind the fingerprint to the exact submitted snapshot after review. Reconstruct the current plan from trusted inputs before each call. The Python helper below refuses changed declarations before sending anything. The server cannot detect changes to inputs it never receives.

```python
from aen.workflow_session import Binding

# original is the unchanged copy submitted for review.
binding = Binding.reviewed(original, fingerprint)
arguments = binding.arguments(current_plan)
reply = await client.call_tool("recheck_workflow", arguments)
if reply.isError or reply.structuredContent != {"trust": "untrusted", "state": "retest"}:
    raise ValueError("Stop and review again")
# Confirm the task is still current and test every handoff locally.
```

4. Each recheck takes a new SQLite snapshot. Any change in the selected histories, failed check, mismatched pin or expired session can stop reuse. End the session on errors, changed inputs, permissions or policy. Discard the binding. Never silently refresh the pin. A fingerprint cannot prove that review happened or authorize any action.
5. One inspection permits up to 32 repeat checks within 15 minutes. Reading evidence does not renew these limits. Restarting loses the plan. Use `--max-check-age-days` separately to limit evidence age. No plan or prior decision is written to SQLite. Keep host logs private.

Run `./run workflow-study` for a complete example using synthetic data, three reader configurations, fresh local tests and a final history change. Use `--tokens` only after optional evaluation setup. The study counts message payloads and makes no model calls.

## Optional contribution preview and learning

Try `./run intake-replay` for a complete temporary workflow and `./run intake-study` for the controls. Both use generated samples. A real host must explicitly opt in and supply sanitized observations. There is no background observer.

Start with the isolated read-only profile `./run mcp --intake --db data.nosync/library.sqlite` on an initialized library. Its only tool is `assess_contribution`. To allow automatic local writes in an authorized test library, add `--write` at launch. That profile exposes only `learn_locally`. Both require an explicit existing file and accept up to 32 tool calls per session, counting rejected calls. Limit restarts in the host. Neither profile offers general browsing or execution.

Example arguments for either tool follow.

```json
{
  "signal": "lesson",
  "problem": {
    "title": "Align reference views",
    "description": "Check generated dimensions",
    "domain": "testing",
    "privacy": "synthetic",
    "keywords": ["dimensions"],
    "environment": {"name": "View fixture", "version": "1.0"},
    "agent": {"client": "Fixture builder", "model": null, "effort": null}
  },
  "approach": "Use separate heights",
  "evidence": {
    "method": "Compare coordinates",
    "source": "Generated box",
    "observed": "Width matched but the heights differed"
  },
  "assessment": {
    "stage": "reference",
    "criteria": {"dimensions": "passed", "alignment": "failed"}
  }
}
```

- Call `aen.intake.prepare(raw, allowed=grants)` before transmission. The example host in `examples/intake.py` uses exact triples of classification, tool name and stage. No grants are enabled by default. Stop if the third return value is null. Only send that prepared payload. Keep project permissions, source exclusions and the choice of writer outside the agent's control. This helper cannot constrain a client with direct writer access.
- For a fresh `lesson`, omit `reference`. The writer saves an eligible problem and first attempt together. Retain the returned `id` and event sequence. For another method, supply `reference` with that `id` and the current event count in `tip`. Keep problem identity, description and keywords stable. Set the current agent and environment on every observation.
- For a `retest`, include the successful attempt's sequence as `reference.target` and its exact approach. A `correction` must name a different successful method after an unresolved failure in that exact environment. Retain the original stage and required criteria. See `examples/intake.py` for concrete requests. The intake path defers histories with unassessed attempts to review.
- `routine`, `transient` and `typo` are host classifications. They stop processing after screening. Only `written=true` indicates an append. A hold leaves nothing queued. If a response is lost, inspect the timeline through a separate reader before any retry. Never automatically upgrade a hold to a general write.
- Possible duplicates are held for review. Besides title and error matching, a repeated description of at least four distinct content words can trigger a hold when the software, privacy class, domain, two or more tags, method, stage and criterion set agree. Explicit reversed endpoints on tagged conversion titles can proceed unless the error signature also matches. No automatic merge occurs. Loose paraphrases still escape.
- The server rechecks the current library under a transaction. Preview does not reserve a result. Submitted observations remain unverified claims. Similarity checks can miss paraphrases. Avoid production or private workflows until privacy and quality controls have been independently reviewed.

## Model and effort per observation

For a newly authorized integration, use `./run mcp --write --require-settings`. This requires explicit `model` and `effort` values on every actor across all write tools, including each actor in a combined history. Use `./run preflight --require-settings` with the same JSON tool request on stdin to check without writing. Add the flag to a constrained validation writer when only one retest is authorized.

Capture the active settings at the time of each action. The local MCP server cannot see the model behind an arbitrary host. The host must supply these settings from authorized metadata. Use JSON null for each unavailable value, including for a deterministic tool. Never substitute the last actor's settings, infer an effort from output length or transmit a reasoning trace. In Python use `Agent.for_write()` to prepare the agent object with explicit unknowns.

The acting client owns the event. The optional `directed_by` field describes its immediate director. The example below is fictional.

```json
{
  "client": "Renderer",
  "identity": "client-reported",
  "model": "Pine 3",
  "effort": "high",
  "directed_by": {
    "client": "Planner",
    "identity": "operator-reported",
    "model": "Maple 2",
    "effort": "high"
  }
}
```

Handoffs and operator reports require explicit settings even on the compatibility writer. Legacy single-agent clients can still omit settings there. Compact records omit nulls. Read an absent value as unknown. Use `get_experience_timeline` or `get_attempt_evidence` to inspect claims. Neither rank nor verification level depends on the reported models. Upgrade all readers to record format 1.3 before writing the first handoff.

## Optional topic discovery

After a cautious lookup withholds an answer, a separate reviewed reader can offer possible task names. Prefer asking for the missing detail directly if that is simpler. Use `./run mcp --reviewed --lookup-only --discover text --db data.nosync/library.sqlite`. Substitute `related` to allow one outgoing related title. Only `discover_topics` is available. Example arguments for a library containing tagged conversion histories follow.

```json
{"query":"Change the format of this table","tags":["conversion"],"environment":{"name":"Data tool","version":"2.0"}}
```

The reply contains `trust: untrusted`, `status: discovery only` and zero to three alphabetical topics with `title` and `via`. An empty library gives an empty list. Supply one to four known tags, the software and exact version, and any relevant environment restrictions. The reader abstains if more than 48 records match the initial scope. It excludes ambiguous duplicate titles. This tool never supplies a method field, record identifier or verification credit.

Titles are untrusted free text and can themselves contain misleading advice. Opposite directions can appear together. Never select the first title automatically, execute a title or retry using it as an instruction. Confirm the intended task and direction separately, perform a new scoped lookup, inspect the evidence and run a known local test before relying on a fix. A related link adds no evidence.

Do not configure a general writer just to inspect evidence. A host with shell or file access can bypass a tool restriction. Restrict the surrounding process and protect logs.
