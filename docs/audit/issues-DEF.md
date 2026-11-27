# Issue drafts for audit sections D, E, F

One issue per section. Each point links to a test in `tests/audit/` on branch
`audit/testing-pinning`; the strict xfails there fail today and must be unmarked when fixed.
Details and severities: `docs/audit/testing-pinning.md`.

---

## Issue D: the tests cannot show that a converter is right or that `measured` is true

**Title:** Testing quality: `measured` has no reproducible evidence, goldens are converter snapshots, fixtures cover 10 to 85% of converters

**Body:**

SPEC 3.4 lets a reader trust a converter for the harness versions in `CONVERTER['measured']`.
Nothing in the repository or CI reproduces that claim, and the tests could not catch a
converter that is wrong in a consistent way.

- **D1** No script, manifest or CI step backs any `measured` list (claude-code 2.1.296, codex x7,
  grok 1.0.92, antigravity 1.5.18, opencode x7). Evidence is prose in `adapters/*.md`. The goldens
  contain `measured` only because the converter wrote it. Fixture harness version is `9.8.7`, in no list.
  `adapters/opencode.md:256` cites converter 0.1.3 while 0.2.0 ships. The Codex golden carries a fake
  converter header (`constructed-codex-fixture 9.8.7`).
- **D2** Each golden was committed or edited together with the converter change it covers. They are
  regression snapshots. Meaning (turn boundaries, `of`, actors) is asserted by hand in the per-converter
  tests, but OpenCode has no fixture or golden, and Codex and OpenCode tests patch `CONVERTER`.
- **D4** Converting only the fixtures gives branch coverage of claude_code 78%, codex 61%, grok 83%,
  antigravity 85%, opencode 10%. Mapped record types in no fixture include Claude Code `Bash`, `Task`,
  `compact_boundary`, `redacted_thinking`; Codex `compacted`, `turn_context`, `function_call`,
  `McpToolCall`, `FileChange`, `turn_aborted`. No test touches `.jsonl.zst`.
- **D5** A line holding a 100,000-deep array raises `RecursionError`, which is not in
  `dump.INPUT_ERRORS` (`src/wadachi/dump.py:23`), so one bad line aborts the whole `wadachi dump`
  with a traceback. Everything else tried (truncated JSON, lone surrogates, 2^53+, 1e400, 8 MB line,
  empty, NUL, BOM, NaN, duplicate keys) yields a named problem or a counted failure.
- **D3** is fine: output is byte-identical across `PYTHONHASHSEED`, `TZ=Pacific/Chatham`, `LC_ALL=C`.

Proposed: (1) a names-only shape manifest per measured version plus a script that diffs it against a
sample of real files, run by whoever extends `measured`; (2) a real OpenCode fixture built by a script,
with a golden under the shipped `CONVERTER`; (3) a per-converter fixture-only coverage floor in CI;
(4) add `RecursionError` to `INPUT_ERRORS`; (5) a `.zst` round-trip test.

Tests: `test_d1_*`, `test_d2_*`, `test_d4_*`, `test_d5_*` in `tests/audit/test_d_testing_quality.py`.

---

## Issue E: nothing pins what a converter version means

**Title:** Versioning: converter output can change without a version bump; installs and CI are unpinned; `unmeasured` is a bare count

**Body:**

- **E1** Package version 0.1.0, no git tag, converters 0.2 to 0.4, README installs the moving default
  branch (`README.md:72`). A converter edit with a regenerated golden passes the whole suite with the
  version unchanged (`test_e1_existing_suite_does_not_notice_a_regenerated_golden`).
  `tests/audit/golden_versions.json` maps `name@version/fixture` to the sha256 of the golden bytes under
  the shipped converter; `test_e1_golden_output_matches_the_committed_version_table` fails when output
  changes without a bump, and `test_e1_table_rows_are_append_only_against_origin_main` fails when a
  released row is edited. Proposed: adopt it, tag a release, pin the README.
- **E2** CI actions are pinned by tag (`.github/workflows/ci.yml:14-15`), dependencies are `>=` only with
  no lock or constraints, and CI installs without the zstd extra. Good news: canonical output does not
  depend on jsonschema or float formatting (RFC 8785 vectors pass; validator verdicts and messages are
  identical between jsonschema 4.18.0 and 4.26.0 on all 85 conformance inputs). One real dependence:
  the OpenCode `f1.sha256` is a hash of a SQLite backup copy, whose bytes 96 to 100 are the converting
  host's libsqlite3 version, so the same database hashes differently on another host and never equals
  the file on disk. Propose documenting that in SPEC 3.3 and pointing at `--keep-raw`.
- **E3** `unmeasured` is a count in dump's output with exit 0. No session id is printed, the store holds
  no marker, `wadachi validate` is silent. `None` is `unversioned`; `""`, `"dev"`, `"v1.0"` and `"1.0 "`
  are `unmeasured`; an empty `measured` list marks everything unmeasured; a converter without the key is
  never reported. Propose printing ids (or `--strict`) and a header-only check command.
- **E4** `wadachi/0.2` files get `version` and nothing else only if they happen to be 0.1-canonical and
  parseable: `read_lines` runs before the format check (`validate.py:200` vs `:212`), so a 0.2 file
  written with different canonicalisation, or with a line this reader cannot parse, is also reported with
  `canonical`/`json`. SPEC 15 says "checks nothing else". Propose reading the header line first.

Tests: `tests/audit/test_e_versioning_pinning.py`.

---

## Issue F: reading and writing sources is not safe under change, concurrency or odd mounts

**Title:** Sources: wrong session stored after a file swap, non-atomic store writes, read-only WAL databases, same-id overwrite

**Body:**

Fine (pinned by passing tests): live JSONL stops at the last LF and the hash covers exactly those bytes;
a rewrite after the single read cannot change hash or kept raw; SQLite backup includes committed WAL rows
and is never torn while another process writes (40 snapshots); `~` rewriting handles symlinked homes,
sibling prefixes, `HOME=""`/`/`; missing `herdr` and ids shared between harnesses behave.

Not fine (strict xfails):

1. **Selected session replaced before read.** `--from-herdr`/`--self` choose by id at discovery, then
   read again; a file replaced in between is stored as the other session with `converted=1 failed=0`.
   Check the native id after the frozen read.
2. **Store writes are not atomic.** `write_session` (`base.py:370`) opens the final file for writing, so
   a reader or a crash sees an empty or partial session (observed: 0 bytes of 6.3 MB). `_keep_raw`
   (`dump.py:116`) does the same, and a partial blob then makes every later `dump --keep-raw` raise
   `DumpError` and stop all harnesses. No lock between two dumps. Use temp file plus `os.replace`, rewrite
   a bad blob, flock `store/.lock`.
3. **Read-only mounts.** A cleanly closed WAL-mode OpenCode database in a read-only directory (the
   `--ro-bind` case in `docs/containers.md`) fails with "attempt to write a readonly database" and is
   counted `failed=1` with no reason. Retry with `immutable=1` when no `-wal` exists, or copy first.
4. **Paths.** A non-UTF-8 file name is rewritten to U+FFFD in the header (the path no longer names the
   file) or, with a path-derived id, fails with `UnicodeEncodeError`. Two files with one native id (a
   truncated backup next to the real one) both convert, the last in sort order overwrites the complete
   one, and every later run reconverts both. A skipped session keeps a provenance path the source has
   left. The header differs by `$HOME` for identical bytes (ids stay equal).
5. **Herdr and `--self`.** Valid JSON of the wrong shape (`{"snapshot": []}`, `"panes": null`) raises
   AttributeError/TypeError with a traceback. Panes with status `stopped`/`exited` are dropped, which are
   the sessions that just ended. `--self` without an exact id takes the newest session recorded in the
   same cwd and exits 0 even with two agents in that directory (note on stderr only). A stale id counts
   `failed` but is not named.

Tests: `tests/audit/test_f_sources.py`.
