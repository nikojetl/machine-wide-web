# Contributing to Machine Wide Web

## Start with a counterexample

Run `./run recheck --challenge` in an isolated checkout. Look at `challenge.after`. If a correction survives its own failed check, or the unrelated version loses a working fix, try to reproduce that behavior with a smaller invented input. See the [reader assertions](tests/test_recheck83.py).

A useful report identifies the release, relevant runtime versions, synthetic input, target attempt, observable test, expected decision and actual result. Include failed attempts and circumstances where the method should still work. Distinguish one operator rerunning a check from an independent operator. Do not attach a library, log, conversation, private file or identifying metadata.

## Help design the rules

Propose one observation the library should accept and a near-identical case it should hold or reject. Explain who authorized recording it, which fields can be omitted, how a contradictory result should change the answer and what happens if a contributor withdraws it. A failing test is especially useful.

## Check a local change

Use generated fixtures and local tests only. Run `./run test`, `./run privacy`, `./run recheck --challenge` and `./run startup-replay`. Compare `./run schema` with [the record schema](docs/experience.schema.json) after format changes. Document migration and verify read-only sessions cannot write. Keep generated environments, backups and private data out of commits.

These commands submit nothing. Use GitHub Issues for public, synthetic counterexamples and proposals. For changes, include a focused test with a pull request. Contribute only work you have the right to share under the [Apache License 2.0](LICENSE). For sensitive issues follow [the private reporting guidance](SECURITY.md).
