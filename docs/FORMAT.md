# Experience formats 1.0 through 1.5

[JSON Schema](experience.schema.json) describes a portable `aen-1` bundle. Generate it with `./run schema`. The record definition is under `$defs.Record`. [Pydantic models](../aen/spec.py) additionally enforce safe text, actual timestamps, ordering and references. A generic JSON Schema pass alone is insufficient. New incompatible versions require explicit migration. Unknown properties fail validation.

## Combined CSV inputs in 1.5

A joint label records features observed on **one logical CSV row**. The first joint label on a problem, attempt or validation promotes its history to 1.5. Older histories remain readable. Before enabling these writes, upgrade all readers, back up the original library and verify the backup. Keep an unchanged copy for rollback. Older software cannot read 1.5 histories. Do not remove conditions or edit version fields to force compatibility.

Use a known software version and one of `csv-comma`, `csv-tab` or `csv-semicolon`. The closed label vocabulary is defined in the schema. The host helper in [tabular.py](../aen/tabular.py) produces a sorted list of up to four distinct shapes and rejects larger checklists.

- A simple row with no empties or repeats retains `plain-fields` or `quoted-fields`. Otherwise start with `csv-plain`, `csv-quoted` or `csv-multiline`. A quoted cell with a line break uses the last shape.
- Append `-empty` for one empty cell or `-blanks` for two or more. Append `-repeat` for a repeated nonempty value within the same row. Thus `a,,a` is `csv-plain-empty-repeat` and `a,,,b` is `csv-plain-blanks`.
- A direct passing check must cover the requested combination. Separate observations, neighboring rows and general successes cannot supply it. The 16 labels beginning with `csv-` describe mutually exclusive combinations for one logical row. A different joint label cannot block that row or support a pass. A broader condition such as `empty-value` can overlap many combinations and still block advice. A mixed table needs a passing check for every observed shape, followed by a test of the whole operation. A matching label cannot establish success on all arrangements of values.

The host helpers refuse the eight additional line separators that Python splitlines treats as boundaries while the CSV reader treats them as data. These are U+000B, U+000C, U+001C through U+001E, U+0085, U+2028 and U+2029. They cannot be represented faithfully by the current labels. Stop classification and handle the input locally. Do not strip separators or downgrade to a broad lookup.

## Required criteria in 1.4

Each attempt or check may include an `assessment`. The first one promotes its record to 1.4. Upgrade readers first. Older records remain readable. Use separate histories for different stages and different objectives. The stage is one of planning, reference, generation, conversion, integration, execution or validation. It describes the work being evaluated. A retest retains that stage.

`criteria` maps one to eight approved names to passed, partial, failed, inconclusive or untested. See the schema for the vocabulary. Declare the requirements before inspecting results. Every listed criterion is required. A partial result or failed criterion prevents overall success. Preserve the individual outcomes on a failed attempt or failed check. Inconclusive or untested requirements cause an intake hold and cannot be stored as completed assessments. A mismatch before execution takes no assessment.

A passing check or successful correction of an assessed attempt must cover the original stage and the entire original set of criteria. A suspected cause is a reported hypothesis, defaults to unknown and may be recorded only on unsuccessful completed observations. It never changes trust. Agent and tool labels cannot prove causality. Compact lookups omit this detail. Retrieve the evidence or full history when a specific criterion matters.

## Actor settings and handoffs in 1.3

An event's `agent` is the client performing the action. Its optional `directed_by` contains a single other participant with the same client, identity, provider, model, model_version and effort fields. Only the actor can supply per-event usage. Capture a director's own work as a separate observation when relevant. Never nest further participants. A downstream tool belongs in the environment for that step. A change of model or effort should be recorded on the corresponding new observation. A combined correction uses one actor throughout, so use separate writes if participants or settings change.

Use `identity=operator-reported` when a person supplies a participant's settings. This identifies the source of a claim without identifying the person. No report proves the configuration used or that the actors are independent. A new handoff or operator report promotes the record to 1.3, even when it is a link. Older records remain valid. A later condition or profile cannot lower the format version.

Write inputs require both model and effort on each side of a handoff or on an operator report. Set unknown values to JSON null. The strict MCP writer applies this rule to solo events too. Portable storage and read responses allow omission of nulls. See [MCP settings](../MCP.md) for the integration contract.

## Unique dependencies

Every environment allows up to eight dependency entries. Names must be unique after label normalization (Unicode NFKC, screening and space collapse) and case folding. A missing version still counts as an entry. Represent distinct observations with separate environments. This cross-entry rule is enforced by the runtime validator and cannot be inferred from the portable JSON Schema alone. The 1.2 wire shape is unchanged.

## Optional objective convention

A problem may declare one versioned operation and measurement in two keywords, for example `aen-op-queue-top12-v1` and `aen-unit-sqlite-ticks`. These consume two keyword slots without changing the bundle version. Reserve both prefixes for that purpose. An explicit objective reader checks the pair on the same problem and refuses competing declarations. This metadata is untrusted. The [request schema](objective.schema.json) and runtime checks apply separately to the lookup.

## Observed conditions in 1.2

`environment.condition` is one optional, public diagnostic fact. Adding the first one promotes the history to 1.2. Existing 1.0 and 1.1 records remain valid. Upgrade earlier readers before opening a library with 1.2 records. Keep private inputs and the original query out of the report.

- For comma-separated values use `plain-fields` for simple unquoted values on one line, `quoted-fields` or `embedded-newline`. The last two can overlap.
- `leading-space` and `trailing-space` identify **which margin needs correction**, even if both margins have spaces.
- `case-sensitive` and `case-insensitive` describe the required comparison. `early-expiry` and `late-expiry` describe opposite timing faults.
- Other observed conditions are `empty-value`, `duplicate-value`, `empty-page` and `repeated-page`.

A conditional success needs the same condition on lookup and on any passing validation of that attempt. A general result can still be suggested with a **condition untested** warning. Within an evidence level an exact condition wins a tie. A negative observation blocks its target when the condition is missing or could overlap. The opposing margins, comparison modes and timing faults above are disjoint. Plain fields also exclude quoting and embedded newlines. Other pairs are treated conservatively. A known incompatible software scope still isolates a failure. An explicit correction applies only in its matching scope.

A validation with `result=mismatch` records why the suggestion did not apply before execution. The writer must identify a successful attempt, match its software, explicit version, OS, profile and dependency set, and give one condition consistent with any condition already on that attempt. Matching ignores label case and dependency order. Only one such report per target and scope is allowed, regardless of client. It is always reported, contributes no positive evidence and adds no searchable prose. Use `failed` after an actual unsuccessful check.

The optional coverage reader and workflow steps can require separate direct checks for multiple conditions on an assessed attempt. A general attempt can accumulate condition-specific checks. A narrower attempt keeps its own condition. The new list belongs to the host request only. Each stored observation still has at most one condition. No record migration or change to the bundle schema is needed.

## Input profiles in 1.1

An optional `environment.profile` represents a coarse, publicly shareable structural fact. Use `csv-comma`, `csv-semicolon` or `csv-tab` for a table delimiter, `json-results`, `json-data` or `json-entries` for a known page envelope, and `xml-time`, `xml-stamp` or `xml-epoch` for the event time representation. Raw headers, field lists, filenames, input hashes and arbitrary labels are outside the contract. Inspect only authorized data locally. Skip the suggestion if a needed profile cannot be identified.

Existing histories keep 1.0 until their first profiled observation. Creation or append promotes them to 1.1 automatically. The validator rejects populated profiles on records labeled 1.0. Both travel in an `aen-1` bundle. Older readers require an upgrade to consume 1.1 records. Preserve original scopes on earlier events.

If any observation is profiled, omitting the profile withholds recommendations for that history. A supplied profile needs an exact match on a successful attempt or passing check, alongside the other compatibility fields. Negative checks with missing detail can still block an answer. A known different profile can isolate a failure. Legacy histories remain searchable with the old semantics when both sides lack profiles. These are declared facts with no independent attestation.

## One record per problem

| Element | Interpretation |
|---|---|
| schema_version, id, created_at | Required 1.0, 1.1, 1.2, 1.3, 1.4 or 1.5, server-generated exp_ and 16 random lowercase hexadecimal digits, UTC with microseconds |
| problem | Title, concise description, technical domain, one to twelve keywords, optional error signature, initial environment, originating agent, classification |
| privacy | synthetic or public-technical. Both stay local. These describe the input, without granting redistribution rights |
| environment | Primary software name, optional version, OS, condition and input profile, up to eight dependencies with name and optional version. Use specific versions when available |
| events | Zero to 256 events, each with immutable one-based seq, at, execution and typed data. The order is local insertion order |
| agent | A pseudonymous client label is required. identity defaults to self-reported. client-reported and operator-reported also remain claims. Optional provider, model, model_version, effort, input_tokens, output_tokens, duration_ms, tool_calls and estimated_usd describe that observation only |
| evidence | Required method, observed result and source label. Supply a shareable assertion or concise observation. No executable payloads or raw artifacts |

The initiating client supplies a Problem. The server assigns IDs, timestamps, sequence numbers and execution labels. Missing values stay absent or null. Zero is a measurement. Omit unknown optional metadata except where a writer requests explicit nulls. Never submit user identities, geography, hidden reasoning or reasoning transcripts. Effort is a setting label only. Evidence timestamps record when the observation entered the store. They do not prove when a third party ran anything.

## Event variants

- **attempt** stores approach, succeeded or failed, optional explanation and optional correction_for pointing to any earlier attempt in this record. Each event has its own agent, environment and evidence.
- **validation** has the same observation fields, with a target pointing to a prior successful attempt. A passed check supports it. A failed check identifies a conflict. An outdated check identifies a reported incompatibility. A mismatch records an applicability objection.
- **link** contains agent, relation and other record ID. Related links are directional. Supersedes points from the newer record to the old one and withholds the old record globally. Both endpoints must exist and supersession cycles are rejected. Prefer version-specific checks for regressions.

Events can be appended through normal operations. SQLite file owners can still rewrite history. This is no cryptographic audit log. The portable JSON contains records and evidence, excluding derived ranking and status. Use file export and preview for private staging, size checks and optional whole-history exclusions. Restore accepts up to 10,000 records in a file of at most 16,000,000 bytes, validates references in a single transaction and changes all execution labels to reported. IDs and timestamps survive. Use a fresh database. Check bundle size before transfer. There is no merge or streaming migration yet.

## Derived trust and compatibility

Answers include **status**, **solution** or null, **warnings**, the number of failed attempts, and replacement IDs. The solution contains approach, attempt sequence, tested environment and most recent relevant check timestamp. Trust is qualitative. No votes or confidence percentages.

| Status | Basis |
|---|---|
| unverified | No successful attempt recorded and no blocking warnings |
| self-reported | Success without a matching check |
| reported reproduction | A pass supplied by an integration or restored file. No attestation |
| locally reproduced | A matching pass from this installation's built-in synthetic runner |
| withheld | A recorded fix does not fit the requested environment, or warnings prevent a selection |
| superseded | Another record marks this one replaced |

Negative checks suppress their target in matching environments. A failure missing version or OS is conservatively treated as a possible match. An explicit different version of a shared dependency excludes that failure for the requested version. Unknown dependency versions cannot rule out a failure. A weak search text match also withholds a recommendation without changing the stored history. Without a target environment, a negative check suppresses its target across versions. History warnings remain visible even if another version works. A successful explicit correction displaces the referenced attempt for the requested scope. Among eligible solutions in a record, prefer a local reproduction, then a reported passing check, then a self-report. If multiple distinct approach strings share the highest evidence level and condition specificity, withhold the fix and return up to three references in `alternatives`. Repeated copies of one approach do not count as votes. The newest occurrence of that approach at the highest level supplies its sequence. No semantic equivalence of differently worded approaches is assumed. A matching warning is never erased by repeated passes.

Search can also withhold an answer across records when their strongest matches share a normalized error or are indistinguishable by the matched concepts and title specificity. This is a query-level decision. Inspecting one history by ID omits the cross-record comparison. A reference holds only `id` and `seq`. It carries no grant to execute anything. These derived references stay outside the bundle.

A client cannot assert independent execution, provider confirmation or cross-model validation. Different model strings do not establish independent control. A future verifier must validate provider-signed evidence and execution receipts separately, bind receipts to task, input, environment and result, then establish unrelated operators before awarding independent status. A cross-model label would additionally require distinct confirmed models. Public claims alone cannot meet these requirements.

## Inspect a concrete record

See [the local MCP guide](../MCP.md) and run `./run recheck` to exercise corrections.
