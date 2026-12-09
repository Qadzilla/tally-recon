# Verification

Every claim in the README, and the command or test that checks it. Commands run from the
repository root unless they start with `cd`. Test paths are relative to `python/`; run
one with `cd python && uv run pytest <path>::<name>`.

## Run everything

```bash
cd python && uv sync --locked
cd python && uv run ruff check src tests ../scripts && uv run ruff format --check src tests ../scripts
cd python && uv run mypy src tests ../scripts
cd python && uv run python -m tally.devtools.money_guard src/tally
cd python && uv run pytest --cov=tally --cov-report=xml
cd python && uv run python ../scripts/check_coverage.py coverage.xml
uv --project python run python scripts/qa_oracle.py --check
uv --project python run python scripts/export_openapi.py --check
uv --project python run python scripts/scan_secrets.py
uv --project python run tally bench --write docs/benchmark.md
TALLY_AI=offline uv --project python run tally eval qa --ai offline --write docs/qa-eval.md
cd web && pnpm install --frozen-lockfile && pnpm check:api && pnpm typecheck && pnpm lint && pnpm test && pnpm build
cd web && pnpm exec playwright install chromium && pnpm e2e
cd python && uv export --frozen --no-dev --no-emit-project --format requirements-txt > /tmp/req.txt && uv run pip-audit --strict --disable-pip -r /tmp/req.txt
cd web && pnpm audit
```

After `tally bench --write` and `tally eval qa --write`, `git diff docs/` should show
only the timestamp and timing lines; any other change means the results moved.

CI (`.github/workflows/ci.yml`) runs all of these on every push, plus a Docker build of
the demo API image.

## Claims

### Opening paragraphs

| Claim | Checked by |
| --- | --- |
| Pairs bank transactions with ledger, bills, receipts or any CSV | `tests/ingest/test_ingest.py`, `tests/reconcile/test_engine.py::test_multi_source_rollup` |
| Every pair has a tier, a confidence and an explanation | `tests/reconcile/test_engine.py` (tier tests), `tests/reconcile/test_golden.py` |
| Every unmatched item has a reason | `tests/reconcile/test_engine.py::test_near_miss_explains_the_closest_candidate`, `::test_no_candidate`, `::test_record_outside_period`, `::test_duplicate_record_is_flagged_not_matched_by_tolerance` |
| Totals for every source balance to the cent | `tests/reconcile/test_engine.py::test_totals_balance_with_differences`, `tests/reconcile/test_properties.py::test_amounts_are_conserved`, `tests/api/test_api.py::test_reconciliation_summary_balances` |
| Trust rules decide auto-acceptance; the rest goes to review | `tests/reconcile/test_trust.py` |
| Decisions are kept in an append-only, verifiable audit log | `tests/test_audit_workspace.py`, `tests/cli/test_cli.py::test_audit_verify_and_tampering` |
| Flags unusual spend, writes a brief, answers with citations | `tests/insights/test_alerts.py`, `tests/ai/test_brief.py`, `tests/ai/test_qa.py::test_offline_answers_are_validated_and_cited` |
| Read-only: cannot move money or change anything at the bank | `tests/rho/test_routes.py` (all) |
| Screenshot | Written by `cd web && pnpm e2e` (`web/e2e/dashboard.spec.ts`) |

### Quickstart

| Claim | Checked by |
| --- | --- |
| Install with `uv tool install ./python` or `pip install ./python`; the demo needs no account, token or network | Fresh-clone run (Phase 17 notes in `PLAN.md`); `tests/cli/test_cli.py::test_demo_text_and_refuses_to_overwrite` runs under the test suite's network block (`tests/conftest.py`) |
| The demo output shown (2132 transactions; 1973 / 140 / 4 / 0; per-source counts; totals balance) | `tally demo` in an empty directory |
| `reconcile`, `review list/accept/reject`, `audit verify`, `alerts`, `brief`, `ask` | `tests/cli/test_cli.py` |
| Every command takes `--json` with a `schema_version` | `tests/cli/test_cli.py` (each command's JSON test) |
| `tally init`; `tally fetch` reads the sandbox; `--production` needs `RHO_API_TOKEN` | `tests/cli/test_cli.py` (`init`, `fetch` via replayed cassettes, `test_production_needs_a_token`); live: `cd python && uv run pytest -m sandbox` (opt-in) |

### Your own bank statements

| Claim | Checked by |
| --- | --- |
| Bank of America checking, savings and credit card exports, and CSVs with date, description and amount (or debit and credit) columns | `tests/ingest/test_statement.py::test_reads_a_checking_export`, `::test_reads_a_card_export`, `::test_reads_a_generic_export_with_debit_and_credit_columns`, `tests/cli/test_cli.py::test_import_reads_exports_and_reports_what_it_added` (synthetic files only) |
| A real Bank of America checking export imports cleanly | Checked by hand once, on 2026-12-08, on one real 12-month checking export: recognized as `bofa_deposit`, no rows skipped, vendor names looked right in Settings. The file is not in the repository. Real savings and credit card exports have not been checked. |
| Importing the same file again adds nothing | `tests/ingest/test_statement.py::test_reimport_adds_nothing_and_keeps_identical_rows_apart`, `::test_identical_rows_without_references_are_counted_by_occurrence`, `tests/api/test_api.py::test_import_route_creates_a_personal_workspace` |
| A new workspace uses the personal profile | `tests/ingest/test_statement.py::test_import_creates_a_personal_workspace_and_audits_without_content` |
| Card payments and transfers between your accounts are not spending | `tests/ingest/test_statement.py::test_transaction_types`, `tests/cli/test_cli.py::test_import_reads_exports_and_reports_what_it_added` |
| Settings: own categories, vendor rules that apply to future imports, vendor names | `tests/test_settings.py`, `tests/api/test_api.py::test_settings_changes`, `cd web && pnpm e2e` (the settings test) |
| Today, Subscriptions, Budgets, Brief and Ask use your categories and names | `tests/test_settings.py::test_readers_see_rules_nicknames_and_own_categories`, `::test_ask_knows_the_workspace_categories`, `tests/api/test_api.py::test_settings_changes` (transactions) |
| Reconciliation pages are hidden without books | `web/src/components/nav.test.ts` |
| Answers on imported data cite the imported transactions | `tests/ai/test_validators.py::test_imported_statement_ids_are_citations_and_are_checked`, `tests/insights/test_pinned.py::test_pin_answer_and_unpin` |

### Every day

| Claim | Checked by |
| --- | --- |
| Pinned questions are answered on every visit, without a model | `tests/insights/test_pinned.py::test_pin_answer_and_unpin`, `tests/api/test_api.py::test_pinned_questions`, `cd web && pnpm e2e` (the pinned test) |
| Only questions the offline answerer can answer can be pinned; one that stops being answerable shows its refusal | `tests/insights/test_pinned.py::test_only_questions_answered_offline_can_be_pinned`, `::test_a_pin_that_stops_being_answerable_shows_the_refusal`, `tests/cli/test_cli.py::test_pin_add_list_remove` |
| `tally notify`: cash, what is new since the last summary, alerts, budgets, pinned answers | `tests/test_routine.py::test_morning_summary_matches_today`, `::test_the_watermark_is_kept_per_workspace`, `tests/cli/test_cli.py::test_notify` |
| The notification text is passed as arguments, never as script | `tests/test_routine.py::test_notification_text_is_passed_as_arguments_never_as_script`, `::test_notifiers_on_other_platforms` |
| `tally routine`: two launchd agents with no tokens or keys; `--dry-run`, `status`, `remove` | `tests/test_routine.py::test_agents`, `::test_install_status_and_remove`, `tests/cli/test_cli.py::test_routine_commands` (`launchctl` replaced by a recorder; nothing is installed by the tests) |
| `tally serve --dashboard` serves the static dashboard next to `/v1` | `tests/api/test_api.py::test_the_dashboard_can_be_served_with_the_api`, `tests/cli/test_cli.py::test_serve_needs_a_built_dashboard`, `web/src/lib/api.test.ts` (same-origin API base) |

### Reconciliation

| Claim | Checked by |
| --- | --- |
| Each source is matched only against the bank transactions it covers | `tests/reconcile/test_engine.py::test_coverage_limits_bank_items_per_source` |
| Tiers exact, strong, fuzzy, group, unmatched as described | `tests/reconcile/test_engine.py::test_exact_match`, `::test_strong_match_a_few_days_apart`, `::test_fuzzy_by_vendor_within_seven_days`, `::test_amount_within_tolerance_is_fuzzy_and_needs_review`, `::test_split_payment_one_bank_many_records`, `::test_batched_entry_many_bank_one_record` |
| Auto-acceptance only when every difference is within a trust rule; the YAML shown is valid | `tests/reconcile/test_trust.py`; the demo's `.tally/trust_rules.yaml` (same rules) |
| Rule order never matters, including when vendor rules for both sides apply | `tests/reconcile/test_trust.py::test_rule_order_never_matters`, `::test_every_matching_vendor_rule_must_allow_the_difference`, `::test_vendor_rules_that_trust_different_sides_send_to_review` |
| Ties broken by documented keys; same inputs give the same report | `tests/reconcile/test_engine.py::test_equal_candidates_break_ties_by_id`, `::test_greedy_takes_highest_confidence_first`, `tests/reconcile/test_properties.py::test_output_does_not_depend_on_input_order`, `tests/reconcile/test_golden.py` |
| Accepted pairs are kept; rejected pairs are never proposed again | `tests/reconcile/test_engine.py::test_accepted_link_is_applied_first`, `::test_rejected_match_is_not_proposed_again`, `tests/cli/test_cli.py::test_review_accept_and_reject_persist` |
| ... only while the items keep the content the reviewer saw | `tests/reconcile/test_engine.py::test_accepted_link_is_not_applied_when_the_record_changed`, `::test_accepted_link_is_not_applied_when_the_bank_side_changed`, `::test_rejection_lapses_when_the_items_change`, `tests/test_audit_workspace.py::test_acceptance_does_not_carry_over_to_a_changed_record`, `::test_decide_refuses_when_inputs_changed_since_the_report` |
| The audit log detects edited, removed or reordered lines and replays the last run | `tests/test_audit_workspace.py::test_rehashing_an_edited_line_breaks_the_next_link`, `::test_deleting_or_reordering_lines_is_detected`, `::test_cutting_lines_from_the_end_is_detected`, `::test_missing_or_broken_head_is_reported`, `::test_verify_fails_when_the_last_run_is_cut_from_the_log`, `::test_verify_detects_tampered_log` |
| The bridge identity is checked; if it fails, the run fails | `python/src/tally/reconcile/report.py` raises `ReconcileError`; `tests/reconcile/test_properties.py::test_every_item_is_accounted_for_exactly_once` |

### How well it works

| Claim | Checked by |
| --- | --- |
| Held-out precision / recall / F1 table | `uv --project python run tally bench --write docs/benchmark.md` (table "Matched links") |
| Tuning and held-out seeds are separate; held-out were not used in development | Seeds listed in `docs/benchmark.md`; process in `PLAN.md` Phase 7 notes |
| Hard date-shift recall 82.5% and missing-in-bank precision 76.2% (held-out) | `docs/benchmark.md`, "Problem types (held-out seeds)" |
| Q&A: 60 questions; 57/60 overall; 17/20 on the blind split; three failures kept | `TALLY_AI=offline uv --project python run tally eval qa --ai offline --write docs/qa-eval.md`; expected answers checked by `scripts/qa_oracle.py --check` |
| The model-backed Q&A path has not been scored | Stated; no run with an API key exists in `docs/qa-eval.md` |

### Other features

| Claim | Checked by |
| --- | --- |
| Alert types and their explanations | `tests/insights/test_alerts.py` (a positive and a negative test per detector) |
| Brief figures computed in code; a model only phrases | `tests/insights/test_metrics.py`, `tests/ai/test_brief.py::test_invented_figures_fall_back_to_template` |
| Answers cite IDs; unanswerable questions are refused | `tests/ai/test_qa.py::test_offline_answers_are_validated_and_cited`, `::test_out_of_scope_questions_are_refused` |
| Model output is validated; one retry, then the template | `tests/ai/test_validators.py`, `tests/ai/test_phrase.py::test_retry_gets_the_errors_and_can_recover`, `::test_two_failures_fall_back_to_template`, `tests/ai/test_qa.py::test_two_bad_answers_fall_back_to_offline` |
| With a key, Claude is used; without, everything runs offline with the same figures | `tests/ai/test_prompt_provider.py`, `tests/ai/test_claude.py` (real SDK, mocked HTTP), `tests/ai/test_brief.py::test_brief_through_the_real_sdk_with_a_mocked_network` |

### Surfaces

| Claim | Checked by |
| --- | --- |
| MCP server tools are read-only, over stdio | `tests/mcp_server/test_mcp.py::test_tools_are_listed_and_annotated_read_only`, `::test_stdio_server_process` (hashes every workspace file before and after) |
| HTTP API: `/v1`, cursor pagination, OpenAPI schema | `tests/api/test_api.py::test_cursor_pagination_walks_every_item_once`, `::test_cursor_errors`, `::test_stale_cursor_after_a_new_run`, `::test_openapi_file_is_current` |
| Dashboard pages; types generated from the OpenAPI schema | `cd web && pnpm e2e` (all nine pages, the review queue by keyboard, setting, changing and removing a budget, a category, rule and vendor name set and undone in Settings, and a question pinned from Ask, shown on Today and unpinned in Settings), `cd web && pnpm check:api` |
| Subscriptions: a monthly billing day with few off-cycle charges; daily, weekly and twice-monthly spend is excluded | `tests/insights/test_subscriptions.py::test_weekly_and_daily_spend_is_not_a_subscription`, `::test_two_charges_on_the_billing_day_add_up_and_off_cycle_charges_are_one_off`, `::test_a_charge_a_few_days_late_stays_in_its_month`, `::test_an_overdue_subscription_is_stopped`, `tests/api/test_api.py::test_subscriptions` |
| Budgets: pending spend counts, refunds and transfers do not; the projection uses the 3-month average for the days left | `tests/insights/test_budgets.py::test_month_to_date_spend_pace_and_projection`, `::test_projection_past_the_limit_is_at_risk`, `::test_a_past_month_is_complete` |
| Budget limits change only the workspace, are audited, and are refused read-only | `tests/insights/test_budgets.py::test_set_budget_writes_the_file_and_the_audit_log`, `::test_invalid_budgets_are_refused`, `tests/api/test_api.py::test_budgets_read_and_set`, `::test_read_only_refuses_budget_changes` |
| Today: "since your last visit" uses a watermark, so nothing is shown twice or skipped | `tests/insights/test_today.py::test_watermark_round_trip_shows_nothing_new`, `::test_since_is_strictly_after_the_watermark`, `::test_only_alerts_citing_a_new_transaction_are_new`, `tests/api/test_api.py::test_today_watermark_round_trip` |

### Safety

| Claim | Checked by |
| --- | --- |
| `GET` on a fixed list only; refused before I/O; every spec write operation tried | `tests/rho/test_routes.py::test_every_spec_write_operation_is_refused`, `::test_get_allowed_only_for_allow_listed_spec_routes`, `::test_client_refuses_write_before_any_io` |
| Token from `RHO_API_TOKEN` only, never written, redacted | `tests/rho/test_redact.py`, `tests/rho/test_client.py::test_error_message_redacts_token_echoed_by_server`, `::test_token_absent_from_logs`, `::test_client_token_is_redacted_from_tally_logs`, `tests/rho/test_redact.py::test_tally_loggers_redact_registered_secrets`, `tests/cli/test_cli.py::test_errors_are_redacted` |
| Fixtures scrubbed and scanned | `tests/rho/test_recording.py::test_recording_scrubs_and_refuses_secrets`, `::test_save_refuses_token_like_content`, `uv --project python run python scripts/scan_secrets.py` |
| Integer cents; a static check fails the build on floats near money | `tests/models/test_money.py::test_money_rejects_float_and_bool`, `tests/devtools/test_money_guard.py`, `cd python && uv run python -m tally.devtools.money_guard src/tally` |
| Imported bank data stays local: import refuses a workspace git would commit; the scan fails on workspace files, snapshots and bank exports | `tests/ingest/test_statement.py::test_imports_are_refused_inside_a_repository_that_would_commit_them`, `::test_the_demo_workspace_refuses_imports`, `tests/devtools/test_repo_scripts.py::test_secret_scan_refuses_real_bank_data` |
| Settings and imports are audited and refused read-only | `tests/test_settings.py::test_saving_is_audited_and_round_trips`, `tests/api/test_api.py::test_the_demo_refuses_imports_and_read_only_refuses_settings`, `::test_pinned_questions` |
| Tests use no network | `tests/conftest.py` blocks sockets for every test not marked `sandbox`; `sandbox` tests are deselected by default |

### Badges and quality bar

| Claim | Checked by |
| --- | --- |
| Coverage badge | CI `badge` job: `scripts/coverage_badge.py` on the 3.12 run's `coverage.xml` |
| At least 90% line coverage on reconcile, insights, ai, ai/validators, rho, models, ingest | `cd python && uv run python ../scripts/check_coverage.py coverage.xml`; floors tested in `tests/devtools/test_repo_scripts.py` |
| ruff, mypy strict | `pyproject.toml` (`[tool.ruff]`, `[tool.mypy] strict = true`); the lint and type commands above |
