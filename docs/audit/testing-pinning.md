# Audit D-F: testing quality, pinning, reading sources

Branch `audit/testing-pinning`, from `origin/main` at 387da86. Method: prove, do not fix.
Every finding has a test in `tests/audit/`. A problem that is real is a
`pytest.mark.xfail(strict=True, reason="<id>: ...")`: it fails today and turns the suite red
(XPASS) the day someone fixes it, so the mark must then be removed. A behaviour that is fine is
pinned by a passing test. `src/` is untouched. All fixture content is constructed, home `/home/user`.

Run: `.venv/bin/pytest -q` gives 484 passed, 2 skipped, 40 strict xfails. The skips are the Unicode
15.1 test that was already skipped and the table-append-only check, which needs the table on
`origin/main`. Baseline before the audit: 322 passed, 1 skipped.

Severity: **trust** = breaks a trust claim, **loss** = loses data, **cosmetic**.

## D1. Evidence for `CONVERTER['measured']`

| Converter (version) | measured claim | Evidence in repo or CI |
|---|---|---|
| claude-code 0.4.1 | `2.1.296` | prose only: `adapters/claude-code.md`, `adapters/README.md`. No script or manifest. The goldens contain the string only because the converter wrote its own `measured` list into them. The fixture's `harness.version` is `9.8.7`, which is in no measured list. |
| codex 0.3.1 | `0.154.0` ... `0.167.1` (7) | prose table in `adapters/codex.md` (16 rollouts). None. The committed golden carries a fake converter header, `constructed-codex-fixture 9.8.7`, so the real CONVERTER never reaches any golden. |
| grok 0.2.1 | `1.0.92` | prose `adapters/grok.md`. None. |
| antigravity 0.2.2 | `1.5.18` | prose `adapters/antigravity.md`. None. |
| opencode 0.2.0 | 7 versions | prose `adapters/opencode.md`, which says "Converter 0.1.3 converted all 145 discovered sessions" (line 256). That is an older converter than the 0.2.0 that claims it. No fixture or golden. |

No tool, manifest or CI step reproduces any claim. The corpus is private, which is fine, but then the
repo should carry what can be carried: a per-version manifest of record types and field paths
(names only, no content) that a script can diff against a fresh sample.

## D2. Goldens and what is asserted

Each golden was added in the same commit as, or edited together with, the converter change that
needed it (`git log -p`: e7b9499, c3d7952, 69a2b1e, 9de28b9, then lock-step edits 46ecfcb, 1b2e24d,
9599fe2, each of which also changes `src/wadachi/convert/`). No commit message says the golden was
written by hand first. They are snapshots of the converter, not independent oracles.

- Byte equality only: `test_constructed_sessions_match_expected_output`,
  `test_matches_expected_output` (antigravity, grok), `test_constructed_goal_continuation_matches_expected_output`.
- Meaning asserted: turn boundaries and event type/actor sequences (`test_parent_events`,
  `test_events_and_links`, `test_events_sources_and_links`, codex `test_constructed_harness_task_ids_match_output_turns`),
  `of` links (`note["of"] == agent_call["id"]` and the like), digests.
- OpenCode has no fixture and no golden. Codex and OpenCode tests run under a monkeypatched fake `CONVERTER`.
- Added here: `test_d2_meaning_not_just_bytes` derives seq, turn, `of` backward links and
  tool_result actors from the output of every fixture without reading a golden.

## D3. Determinism

Six fixtures (five goldens and a constructed OpenCode database) converted in a subprocess under
`PYTHONHASHSEED` 0, 1 and random, `TZ=Pacific/Chatham`, `LC_ALL=C`, `PYTHONUTF8=0`: byte-identical
(`test_d3_*`). Pinned, no finding.

## D4. Coverage (fixtures only)

`pytest --cov` over the whole suite is 91% overall. Converting only the committed fixtures gives
branch coverage claude_code 78%, codex 61%, grok 83%, antigravity 85%, opencode 10%
(`test_d4_fixtures_alone_exercise_most_of_each_converter`). Mapped but never exercised by a fixture
(pinned in `test_d4_pin_mapped_but_unexercised_record_types`): Claude Code `Bash`, `Task`,
`compact_boundary`, `redacted_thinking`; Codex `compacted`, `turn_context`, `world_state`,
`function_call`, `function_call_output`, `token_count`, `McpToolCall`, `FileChange`,
`ContextCompaction`, `ImageView`, `web.search`, `turn_aborted`; Antigravity `manage_task`,
`read_url_content`. The suite does not touch `.jsonl.zst` at all.

## D5. Malformed input

Truncated JSON, lone surrogates (escaped and raw), 2^53+ integers, 1e400, 8 MB line, empty file,
LF-only, NULs, BOM, CRLF, NaN, duplicate keys: validator and the four JSONL converters name a
problem or raise a ValueError, never hang (pinned). One real crash: a 100,000-deep array raises
`RecursionError`, which is not in `dump.INPUT_ERRORS`; `wadachi dump` dies with a traceback.

## E-F findings

| id | finding | evidence | severity | one-line fix |
|---|---|---|---|---|
| D1a | No artifact in repo or CI reproduces any `measured` claim; evidence is prose | `test_d1_every_measured_version_has_a_reproducible_artifact[*]` (xfail x5) | trust | commit a names-only per-version record-shape manifest and a script that diffs it against a sample |
| D1b | Goldens echo `measured` from src; fixture versions (9.8.7) are in no measured list | `test_d1_goldens_copy_measured_from_src_and_fixtures_are_not_from_a_measured_version` | trust | say in each fixture README that no fixture is of a measured version; give fixtures a measured version only when the shape was diffed against real files |
| D1c | OpenCode measurement cites converter 0.1.3, shipped is 0.2.0 | `test_d1_opencode_measurement_names_an_older_converter...`; adapters/opencode.md:256 | trust | re-run the corpus on 0.2.0 and record the converter version beside the result |
| D2a | Goldens are regenerated snapshots, edited in lock-step with src | `test_d2_goldens_were_regenerated_by_the_converter_not_written_first` | trust | derive expected facts by hand from the input in each test; keep goldens as regression only |
| D2b | Codex golden carries a fake converter header; OpenCode has no golden | `test_d2_codex_golden_was_written_under_a_fake_converter_header`, `test_d2_opencode_has_no_golden_and_no_fixture_directory` | trust | build the OpenCode fixture database from a script and commit a golden; stop patching CONVERTER |
| D3 | Determinism holds across hash seed, TZ, locale, UTF-8 mode | `test_d3_conversion_is_byte_identical_across_hashseed_tz_and_locale` | none (pin) | none |
| D4a | Fixtures alone leave codex 61%, claude 78%, grok 83%, ag 85%, opencode 10% | `test_d4_fixtures_alone_exercise_most_of_each_converter[*]` (xfail x5) | trust | add fixtures per record type; fail CI under a floor measured on fixtures only |
| D4b | No test touches `.zst`, and CI installs without the zstd extra | `test_e2_zstd_path_is_exercised_by_ci_and_tests` (xfail) | cosmetic | add a round-trip test and `.[test,zstd]` in CI |
| D5 | `RecursionError` from a deeply nested line escapes `INPUT_ERRORS`, killing the whole dump | `test_d5_recursion_error_escapes_dump`, `test_d5_jsonl_converters_fail_with_named_error[*-deep]` (xfail x5); dump.py:23 | loses data (one bad line stops every later harness) | add `RecursionError` to `INPUT_ERRORS` |
| E1a | A converter can change output without a version bump and the suite stays green once the golden is regenerated | `test_e1_existing_suite_does_not_notice_a_regenerated_golden`; table `tests/audit/golden_versions.json` and `test_e1_golden_output_matches_the_committed_version_table`, `test_e1_the_table_catches_an_unversioned_behaviour_change` | trust | adopt the table (added here); make CI refuse edits to an existing row |
| E1b | Package 0.1.0, no git tag, README installs the moving default branch, converters 0.2 to 0.4 | `test_e1_there_is_a_release_tag`, `test_e1_readme_install_is_pinned` (xfail); README.md:72; `test_e1_package_version_is_0_1_0...` | trust | tag releases; README `pip install git+...@<tag>`; docs/containers.md already asks for a pinned commit |
| E2a | CI actions pinned by tag (`checkout@v4`, `setup-python@v5`) | `test_e2_ci_actions_are_pinned_by_sha` (xfail); ci.yml:14-15 | trust | pin to commit SHAs |
| E2b | Dependencies are `>=` only, no lock or constraints | `test_e2_dependencies_are_bounded_or_locked` (xfail); pyproject.toml | trust | commit a constraints file for CI; upper-bound jsonschema major |
| E2c | Canonical output does NOT depend on jsonschema or float repr; validator verdicts equal between jsonschema 4.18.0 and 4.26.0 on all 85 conformance inputs, messages included | `test_e2_validator_verdicts_agree...`, `test_e2_float_formatting_matches_ecmascript[*]`, `test_e2_canonical_module_does_not_use_jsonschema` | none (pin) | none |
| E2d | OpenCode `f1.sha256` depends on the host's libsqlite3: backup bytes 96-100 hold the writing library's version; it is also not the hash of the file on disk | `test_f2_snapshot_hash_is_of_the_backup_copy...` | trust | document it in SPEC 3.3, and keep the raw snapshot (`--keep-raw`) as the thing a hash can be re-checked against |
| E3a | `unmeasured` is only a count in dump output, exit 0, no session id, nothing in the store marks it, and validate is silent | `test_e3_unmeasured_sessions_are_named_or_fail_the_run` (xfail), `test_e3_validate_does_not_report_unmeasured_sessions`, dump.py:233-235 | trust | print the session ids, optionally `--strict`; add a `wadachi check-versions` that reads headers |
| E3b | Version classes: `None` is `unversioned`; `""`, `"dev"`, `"v1.0"`, `"1.0 "` are `unmeasured`; empty `measured` list marks everything unmeasured; a CONVERTER with no `measured` key is never reported | `test_e3_version_classes[*]`, `test_e3_converter_without_measured_is_never_reported` | cosmetic | require `measured` in the converter contract |
| E4a | A `wadachi/0.2` file also gets `canonical` and `json` problems, because `read_lines` runs before the format is looked at (SPEC 15: "nothing else") | `test_e4_a_0_2_file_that_is_not_0_1_canonical_gets_only_version`, `..._with_a_line_this_reader_cannot_parse...`, `test_e4_same_inside_a_store_with_annotations` (xfail x3); validate.py:200 vs 212 | trust | read the header line first and stop on a foreign `format` |
| E4b | A canonical 0.2 file alone, or in a store with annotations, gets only `version` | `test_e4_single_file_reports_only_version`, `test_e4_in_a_store_with_annotations_only_version_is_reported`, `test_e4_cli_prints_only_the_version_problem` | none (pin) | none |
| F1a | Half-written last line: reading stops at the last LF; sha256 covers exactly those bytes; a file with no LF gives an empty snapshot | `test_f1_half_written_last_line_is_neither_read_nor_hashed`, `test_f1_header_hash_covers_exactly_the_bytes_up_to_the_last_lf`, `test_f1_file_without_any_lf...` | none (pin) | none |
| F1b | A rewrite after the single read cannot change hash or kept raw | `test_f1_rewrite_during_conversion_cannot_change_hash_or_kept_raw` | none (pin) | none |
| F1c | TOCTOU: with `--from-herdr` or `--self` the id is chosen at discovery, but the file is read later; a file replaced in between is stored as another session (B) with converted=1 failed=0 | `test_f1_file_replaced_between_discover_and_read_is_not_stored_as_the_selected_session` (xfail); dump.py:196-203 | loses data (wrong session stored as the selected one) | after freezing, check the native id equals the selected one; else count failed |
| F2a | SQLite backup includes committed WAL rows; a plain copy of the main file has not even the schema; a concurrent writer never produces a torn copy (40 snapshots, integrity ok, paired inserts equal) | `test_f2_backup_includes_committed_wal_rows...`, `test_f2_backup_is_a_consistent_snapshot_while_another_process_writes` | none (pin) | none |
| F2b | A cleanly closed WAL-mode database in a read-only directory (the bwrap `--ro-bind` case) fails: `attempt to write a readonly database`; counted failed=1 without a reason. A read-only file in a writable directory works; live WAL in a read-only directory works | `test_f2_closed_wal_database_in_a_read_only_directory` (xfail), `..._read_only_file...`, `test_f2_live_wal_in_a_read_only_directory_still_converts`; base.py:80 | loses data (container-mounted copies can't be dumped) | on that error retry with `?immutable=1` when no `-wal` exists, or copy the file to a temp dir first |
| F2c | Not a database or truncated: counted failure, no crash. Backups per dump stay at 2 for any number of sessions | `test_f2_not_a_database_is_a_counted_failure_not_a_crash`, `test_f2_backups_per_dump_do_not_scale...` | none (pin) | none |
| F3a | Session file is rewritten in place (open "w" then write): a reader sees 0 bytes or a prefix | `test_f3_write_session_replaces_atomically`, `test_f3_reader_never_sees_a_partial_session` (xfail); base.py:370-374 | loses data (a reader or a crash leaves an empty or half session) | write to a temp file in the same directory, fsync, `os.replace` |
| F3b | `--keep-raw` writes the blob in place; a partial blob (crash or concurrent dump) makes every later `dump` raise `DumpError` and abort all harnesses | `test_f3_partial_raw_blob_is_repaired_not_fatal` (xfail); dump.py:116-118 | loses data (dump stops until the blob is deleted by hand) | same temp + replace; on a hash mismatch rewrite instead of raising |
| F3c | No lock; two dumps are only safe by writing identical bytes | `test_f3_dump_has_no_lock`, `test_f3_repeated_dump_is_idempotent` | cosmetic | an advisory flock on `store/.lock` |
| F4a | `display_path` rewrites `~` by the spelling of `$HOME`, never resolving symlinks; the same file through its real path stays absolute; a sibling like `/home/username` is not rewritten; `HOME=""`, `/` and a trailing slash are safe | `test_f4_display_path_rewrites_home_without_resolving_symlinks`, `test_f4_home_prefix_sibling_is_not_rewritten`, `test_f4_odd_home_values_do_not_rewrite_every_path[*]` | none (pin) | none |
| F4b | Same bytes dumped under two `$HOME` values give the same id but different header bytes (docs/containers.md promises same ids, not same files) | `test_f4_provenance_path_depends_on_the_converting_hosts_home` | cosmetic | say so in docs/containers.md |
| F4c | An unchanged-hash skip keeps the old header, so its provenance path points where the source no longer is | `test_f4_skipped_session_header_follows_a_moved_source` (xfail); dump.py:219 | cosmetic | compare `files.*.path` in `_unchanged`, or document the path as "first seen" |
| F4d | Non-UTF-8 file names: with a native id the header path is silently rewritten to U+FFFD, so it no longer names the file; without one the path-derived id raises UnicodeEncodeError and the session is counted failed and not stored | `test_f4_non_utf8_file_name_is_recorded_faithfully`, `test_f4_non_utf8_file_name_without_native_id_is_stored` (xfail x2) | loses data (rare in practice) | percent-escape surrogateescape bytes in `display_path` |
| F4e | Same native id under two paths: both are converted, the last in sort order overwrites even when shorter, and every later run reconverts both (converted=2 forever); no warning | `test_f4_same_native_id_under_two_paths` (xfail), `test_f4_same_native_id_two_paths_pin_current_behaviour` | loses data (a truncated copy replaces the complete one) | detect two inputs mapping to one session id; keep the longest or fail loudly |
| F5a | `--from-herdr`: missing herdr binary is a named error (exit 2) and dumps nothing; a stale id not on disk is failed=1, unnamed; ids are matched within each harness | `test_f5_missing_herdr_is_a_named_error...`, `test_f5_stale_snapshot_id_is_counted_failed`, `test_f5_same_id_for_two_harnesses_selects_only_within_each` | none (pin) | print the missing ids |
| F5b | A snapshot of valid JSON with the wrong shape raises AttributeError/TypeError outside the try block: traceback, not a named error | `test_f5_malformed_snapshot_is_a_named_error[*]` (xfail x4); dump.py:41-57 | cosmetic | move the pane loop inside the try |
| F5c | Panes whose agent is `stopped`/`exited` are dropped, i.e. the sessions that just ended | `test_f5_finished_panes_are_still_dumped` (xfail); dump.py:52 | loses data (documented as "live" but a script that dumps at session end gets nothing) | include stopped panes that have a session id |
| F5d | `--self` without an exact id picks the newest session recorded in the same cwd, exit 0, stderr note; with two agents in one directory it can dump the other | `test_f5_self_fallback_does_not_guess_between_two_sessions_in_one_directory` (xfail); dump.py:137,151 | trust | fail when more than one candidate shares the cwd |
| F5e | Two exact self ids (nested harnesses) refuse to guess; an exact id ignores cwd | `test_f5_two_exact_self_ids_refuse_to_guess`, `test_f5_self_with_exact_id_ignores_cwd` | none (pin) | none |
