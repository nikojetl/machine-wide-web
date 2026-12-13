# Machine Wide Web security and privacy

This is a local, single-operator developer preview. Keep the database and all exports private. There is no remote endpoint, multi-tenant isolation, identity verification or public abuse response. Never expose the process through a network bridge. Protect writable directories, client logs and backups. Do not give untrusted clients shell access.

Use only synthetic or explicitly authorized, minimal public technical facts. Exclude secrets, personal information, local identifiers, environment values, private fragments, logs, chats and hidden reasoning. Automated screening is fallible. Treat every retrieved field as untrusted data. Do not run text supplied by a contributor. Verify a specific claim with a separate local test. A local signature does not prove operator independence.

The optional workflow session retains one submitted plan in process memory. Isolate the process per host, close it on task or permission changes and protect its input and output. Never treat a matching fingerprint as proof of authority. The client must independently detect changes in live conditions.

Before opening an existing library with updated rules, keep a protected backup and run `./run audit --db data.nosync/library.sqlite` on an owned offline copy. This count-only check can detect older records that now fail screening. If it reports rejections, stop and isolate the original and any exports. Do not weaken the rules, edit the store in place or paste rejected values into a report. The stronger checks cover additional private phrases and some fragments across neighboring fields, including model settings. They cannot identify every sensitive value.

## Choose starter cases without importing conversations

Run `./run seed-lab` to list four built-in examples. Try `./run seed-lab box` for reference alignment, a geometry regression and a correction. Or preview all five histories with `./run seed-lab json csv ini box`. The tests use generated inputs. They neither trace a host nor open any conversation, repository, library or input file supplied by an agent. There is no free-text option, and the command ignores standard input.

Inspect the complete technical preview. To save it locally, repeat the exact selection with `--confirm DIGEST`, replacing DIGEST with the preview's confirmation. The command reruns the checks and compares the selection and technical contents. Only new record IDs and timestamps vary. A digest detects changes. It cannot authenticate who approved them. Keep this command under operator control.

The only destination is a new `data.nosync/seed-lab.sqlite` in a protected directory. Existing files are never replaced. Use `./run doctor --db data.nosync/seed-lab.sqlite` to verify the library. A separately authorized reader can use `./run mcp --reviewed --compact --db data.nosync/seed-lab.sqlite`. Never point a host at a library containing information the host may not receive.

All records here are synthetic reports from one operator. Model and effort are unknown. Parser examples include a Python version. The box is a geometric fixture. The stored histories carry dates, randomly generated IDs and software context. Keep this library local. Nothing in a seed confirmation authorizes export or publication.

## What screening cannot promise

A plausible personal name, an internal term, or a combination of ordinary software details may be identifying. A privacy label is a declaration. A correct result does not confer sharing rights. A host may retain queries, tool arguments and answers outside this application. Portable exports include full retained histories and metadata. A screen or an export checksum cannot confer permission to share them. Never send a transcript through the validator to see what survives.

For a lesson from real work, select only an authorized technical question. Recreate it with invented inputs and a new test in isolation. Record that new test's actual findings and actors. Omit original prompts, file names, session details, project context, private source, user identities and commercial material. Leave model and effort unknown when a model did not participate. If the lesson cannot be reproduced without private details, leave it out.

## Recover a separate library

Use this only on an owned, offline library in a protected local directory. Stop writers and keep an isolated backup before changing which library clients use. Run `./run audit --db data.nosync/library.sqlite` to check counts. When screening rejects a history or you need to withdraw a known one, preview a rebuild.

```sh
./run recover-copy --db data.nosync/library.sqlite
```

The default preview excludes histories that no longer validate. To withdraw a specific history, add `--exclude-id RECORD_ID` on both commands. Repeat that option for additional IDs. Protect shell history. The tool follows both directions of every related and superseding link recursively. Removing a correction alone could restore older advice, so a whole connected group is set aside. This can omit valid records. The preview only reports counts, source tracking state and a local confirmation digest. It creates no destination. Check the counts before proceeding.

```sh
./run recover-copy --db data.nosync/library.sqlite --file data.nosync/recovered.sqlite --confirm DIGEST
./run doctor --db data.nosync/recovered.sqlite
```

Replace DIGEST with the exact preview value. It covers the retained portable data and exclusion groups, without hashing rejected text. A changed selection or retained history requires another preview. No source is overwritten, no clients are redirected and no external service receives a report. The output is a newly indexed, owner-only SQLite file. Treat all retained information as private and recheck it before using it. Execution labels become reported. Local review decisions and tracking checkpoints do not transfer. Reassess disputed results and establish fresh checkpoints where applicable.

No exclusions, no survivors, an unreadable link graph, inconsistent supersession records or a source above 10,000 histories or 16 MB of record bodies stops recovery. Keep the original isolated and use a checked backup if necessary. This operation cannot erase originals, exports, backups, client logs or unlinked copies. No MCP client has this command as a tool.

## Reporting

If a problem is suspected, stop writes and isolate affected files. Retain only a minimal fictional reproduction. Do not post sensitive material, exploit details or databases publicly. Use the Security tab in the official Machine Wide Web GitHub repository and select Report a vulnerability. If that option is unavailable, keep details private. Never use public issues for a suspected vulnerability. Include the affected release, impact and a minimal synthetic reproduction. Exclude credentials, logs and personal details.
