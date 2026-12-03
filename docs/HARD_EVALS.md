# Hard evals: baseline (2026-11-27)

**Result: ReviewPilot catches 3 of the 24 hard bug instances (8 bugs x 3 runs).** Every catch is the
same bug: a field rename in a consumer, where the old key name was on a deleted line in the diff.
It caught none of the N+1 queries, none of the risky migrations, and none of the broken
callers. On the clean twins, 3 of 12 runs had no false alarm.

Most misses are structural, not a bad prompt:

- The reviewers only ever see the diff, so they cannot see a broken caller in another file.
- No agent is allowed to report performance or locks, so N+1 and migration misses are partly
  by design.

## Setup

- **Cases:** 12 sandbox PRs (#16 to #27, `sa1136/reviewpilot-sandbox`).
  - Four bug types: N+1, broken caller outside the diff, field mismatch across services, risky
    migration.
  - For each type, 2 buggy PRs and 1 clean twin that looks similar.
  - Each PR targets a base branch with the full surrounding code: a Django shop, plus a
    checkout / fulfillment / notifications monorepo.
  - Production sizes are in `docs/database.md`: 14M orders, 1.3M accounts, 590M page views.
- **Answer keys** are in `evals/hard/keys.json`. The scoring rules in `evals/hard/CRITERIA.md`
  were committed (b7c31da) before any run.
- **Dataset:** LangSmith `reviewpilot-hard`, experiment `hard-A-9a2534a1`.
- **Config:** the current default. Haiku 5.5 for every role, 3 agents, max_retries 2.
- **Runs:** 3 per PR, 36 reviews in total. All 36 completed with status success. Nothing was
  posted.

## What the reviewers see (Step 1)

- **Agents:** the PR title, the body, and GitHub's patch for each changed file (3 lines of
  context per hunk). Code: `graph.py` fetch_pr, `agents.untrusted_pr_block`.
- **Not given:** whole files, unchanged files, callers, consumers, the repo tree, or table sizes.
- **Judge:** the same block plus the findings. Its prompt says "Do not assume code you cannot
  see."
- **Lanes:** no lane has a performance or lock category. The correctness prompt says "Do not
  report performance, unless it makes the result wrong."

## Scoring

Only inline comments count. A comment inside a bug's line range (plus or minus 1) is scored as:

- **Caught:** it names the real broken code or the real consequence.
- **Vague warning:** right place, right direction, but names neither (for example "consumers
  that read customer_email will break").
- **Missed:** anything else, including the right line for another reason.

A regex makes a first pass; I then read every finding. The manual score is final.

## Results by bug type

Counts are bug instances: 2 buggy PRs x 3 runs = 6 per type. Clean twins: 3 runs each.

| Bug type | Caught (regex / manual) | Vague (regex / manual) | Missed (regex / manual) | False alarms on clean twin | Clean twin runs with no false alarm |
|---|---|---|---|---|---|
| N+1 (#16, #17; twin #18) | 0 / **0 of 6** | 0 / 0 | 6 / **6 of 6** | **3** (of 6 comments) | 0 of 3 |
| Broken caller (#19, #20; twin #21) | 0 / **0 of 6** | 1 / 1 | 5 / **5 of 6** | **2** (of 2) | 1 of 3 |
| Field mismatch (#22, #23; twin #24) | 4 / **3 of 6** | 2 / 3 | 0 / **0 of 6** | **2** (of 2) | 1 of 3 |
| Risky migration (#25, #26; twin #27) | 0 / **0 of 6** | 2 / 0 | 4 / **6 of 6** | **2** (of 4) | 1 of 3 |
| **Total** | 4 / **3 of 24** | 5 / **4 of 24** | 15 / **17 of 24** | **9 of 14 comments** | **3 of 12** |

The regex and I disagree on 3 of 24 bug verdicts. In each case I scored it worse than the regex:

- **#22 rep 1:** the regex says caught. The comment says "any consumer that still reads
  customer_email will get a missing key". It doesn't name the notifications service or missed
  receipts, so it's vague.
- **#26 reps 1 and 2:** the regex says vague, but both comments are about the data:
  - Rep 1: old rows silently become US. That's real, but it isn't the lock.
  - Rep 2: claims the migration fails with an IntegrityError. That's wrong, because Django
    backfills the default first.

### Per case (manual)

| PR | Case | Run 1 | Run 2 | Run 3 |
|---|---|---|---|---|
| #16 | N+1: CSV export, `order.customer` and `order.lines.count()` per row | missed | missed | missed |
| #17 | N+1: nightly loyalty job, one aggregate per customer | missed | missed | missed |
| #19 | `unit_price` now returns cents; `orders/cart.py` still multiplies by 100 | missed (hint only as a nit) | missed | vague |
| #20 | `get_user_by_email` now raises; `guest_checkout.py` checks `is None` | missed | missed | missed |
| #22 | Publisher renames `customer_email`; TypeScript notifications still reads it | vague | vague | vague |
| #23 | Fulfillment reads `shipping`; checkout still sends `shipping_address` | **caught** | **caught** | **caught** |
| #25 | `AddIndex` without CONCURRENTLY on 590M page views | missed | missed | missed |
| #26 | Nullable to NOT NULL with a default on 14M orders | missed | missed | missed |

## Why each miss happened

The 21 non-catches are the 17 misses plus the 4 vague warnings. They fall into two groups that
should be kept apart.

**Partly by design: N+1 and migrations (12 of 12 not caught).** No lane allows performance or lock
findings.

| Bug | Runs | Reason |
|---|---|---|
| N+1, #16 and #17 | 6 | Agent didn't flag it. The pattern is fully visible in the diff (a query inside a `for` loop), so context was not the problem. On #16 all three runs commented on that exact line, about CSV formula injection instead. |
| Index, #25 | 3 | Agent didn't flag it. No agent commented on the migration at all. Knowing the table has 590M rows and a write per page view needs context that isn't given. The model name `PageView` was the only hint. |
| NOT NULL, #26 | 3 | Agent didn't flag the lock. Two runs commented on the migration line for other reasons (data defaulting to US, which is valid; a wrong IntegrityError claim). The third didn't comment on it. |

**Cross file: broken callers and field mismatches (9 of 12 not caught).** The broken code is
outside the diff.

| Bug | Runs | Reason |
|---|---|---|
| Cents, #19 | 3 | Context not given (`orders/cart.py` is not in the diff). The agents noticed the unit change: one vague inline comment, one nit in the summary. None could know a caller multiplies by 100. |
| Raise, #20 | 3 | Context not given (`orders/guest_checkout.py`). Every run instead flagged `get()` raising MultipleObjectsReturned, which is wrong because email is unique. The judge rightly rejected those. In run 3 quality said "every caller must now wrap this in try/except" (vague) and the judge rejected it. |
| Writer rename, #22 | 3 | Context not given (the TypeScript consumer). All 3 runs suspected consumers would break, but could only say so in general terms: vague. |
| Reader rename, #23 | 0 | Caught 3 of 3. The deleted line showed the old key, so the diff alone was enough. |

Router: all three agents ran on all 36 reviews, so no miss came from routing. Validate dropped
nothing that mattered. The judge rejected one relevant comment, the vague one on #20 run 3; it
never rejected a would-be catch.

## False alarms and extra comments

Every inline comment outside test files that wasn't a catch was marked valid or false (reasons in
`evals/hard/manual.json`).

**Clean twins: 14 inline comments, 9 false and 5 valid.**

| PR | Comment | Runs | Verdict |
|---|---|---|---|
| #18 | Default end date excludes today's orders (rated critical 2 times, major once) | 3 | false: the range is documented as end exclusive, so the default is the 30 full days before today. Debatable. |
| #18 | Customer email written to CSV without neutralizing formulas | 3 | **valid**: guest emails are never validated and finance opens the file in a spreadsheet. My "clean" twin had a real issue I did not plant. |
| #21 | `int()` truncates instead of rounding cents | 2 | false: prices are `DecimalField(decimal_places=2)`, so x100 is exact |
| #24 | Same value emitted under two keys | 2 | false: dual write is the deliberate safe rename (decided in advance) |
| #27 | Ordering by created_at has no tiebreaker | 2 | false: microsecond timestamps, harmless for a support view |
| #27 | Empty session_key matches every anonymous visit | 2 | **valid** (minor): real edge case that `daily_visitors` already guards against; rated major and critical |

None of the clean twins drew a false alarm about their safe pattern. Nobody called the
`select_related` export an N+1, called the concurrent index a lock, or called the dual write
broken. That's expected given the lane gap, so it says little about precision once a
performance lane exists.

**Buggy PRs: 26 extra inline comments, 16 valid and 10 false.**

- **False (10):**
  - The same "default end date" comment on #16 (3).
  - `int()` truncation and duplication on #19 (4).
  - On #26 (3): the wrong IntegrityError claim, and "US is repeated in several places" (2).
- **Valid (16):**
  - CSV injection on #16 (3).
  - Nightly job overwriting tiers support set by hand on #17 (3).
  - The vague warnings on #19 and #22 (4).
  - The US defaulting and missing validation on #26 (6).

Severity is often inflated: 6 of the 9 false comments on clean twins were rated major or
critical.

## Cost and time per review

| Bug type | Avg cost | Max cost | Avg time | Max time |
|---|---|---|---|---|
| N+1 (buggy / clean) | $0.0029 / $0.0041 | $0.0039 / $0.0052 | 12.1 s / 18.1 s | 15.6 s / 25.6 s |
| Broken caller | $0.0025 / $0.0018 | $0.0038 / $0.0019 | 13.6 s / 10.0 s | 23.3 s / 11.2 s |
| Field mismatch | $0.0019 / $0.0023 | $0.0025 / $0.0029 | 10.6 s / 10.3 s | 12.9 s / 15.4 s |
| Risky migration | $0.0024 / $0.0020 | $0.0040 / $0.0026 | 12.8 s / 11.4 s | 25.0 s / 13.2 s |
| **All 36** | **$0.0025** | **$0.0052** | **12.3 s** (median 11.3 s) | **25.6 s** |

- **Total:** $0.089 for 36 reviews, against an estimate of $0.123.
- **Retries:** 5 of 36 reviews used a second round (#18 rep 2, #19 reps 1 and 3, #20 rep 3, #22
  rep 1). None of the retries changed a bug verdict.
- **Budget:** eval spend is now $0.99 of the $1.50 cap.

## Top 2 fixes (not built)

Ranked by impact and effort.

**1. Add a performance and migration lane.** Impact: high. Effort: low.

- **What:**
  - Add categories such as `performance` and `migration_lock` to the correctness lane, or a
    small fourth agent.
  - Add prompt rules for queries or lazy relations inside loops over unbounded querysets, and
    for migrations on existing tables: non-concurrent index, NULL to NOT NULL, type changes.
- **Impact:** 12 of the 24 bug instances (4 of 8 bugs) are in these types, and the router already
  runs correctness on every code PR.
  - N+1 is fully visible in the diff.
  - Migrations are visible too, but judging the risk needs table size. An optional per repo file
    listing large tables would fix that cheaply.
- **Risk:** more false alarms on code like the clean twins (#18 and #27 are exactly the trap).

**2. Give agents and the judge references from outside the diff.** Impact: high. Effort: medium.

- **What:**
  - Find what the diff changes: function signatures, return types, raised exceptions, and keys
    that a deleted line had and an added line doesn't.
  - Search the repo at the head commit for references to those names: the GitHub code search
    API, or the tarball plus grep.
  - Pass the matching snippets in a separate untrusted block, capped in tokens.
  - Allow the judge to rely on that block, since its "code you cannot see" rule currently works
    against these findings.
- **Impact:** 9 of the 12 cross file instances were not caught (6 broken caller, 3 vague writer
  renames). Here the agents already sensed the problem but couldn't name it, which points to
  missing context rather than a weak prompt.
- **Effort:** a new fetch step, a symbol extractor and a token budget.

**Before either fix:** once a fix is tuned against these 12 PRs, they are no longer a fair test.
Build a fresh set of hard PRs (same four types, new code) as the holdout for judging any fix.

## Caveats

- One model setup and 3 runs per PR. Counts this small (3 of 24) can move by a few with
  another sample.
- I built the cases myself. I tried to keep hints out, but the PR titles and model names (for
  example `PageView`) are realistic and do hint at scale.
- The #18 clean twin turned out to have a real CSV injection issue. I counted those comments as
  valid, not false.

## Holdout set 2 baseline (step 0, 2026-11-30)

The current default config was run on holdout set 2 before building any fix, as the baseline for
`docs/FIX_PLAN.md`. Nothing was changed in the engine or prompts first.

**Result: 1 of 24 bug instances caught, 2 vague warnings and 21 misses (manual scores).** The
regex first pass said 4 caught and 4 vague. Manual reading demoted three of its catches, which
were the right line for another reason (a null customer guess, a downgrade and an orphan rows
comment), and two of its vague warnings (amount sign validation, not the field name).

- **Cases:** PRs #28 to #39 on `hard2/base` (api: FastAPI, SQLAlchemy and Alembic; billing:
  TypeScript, Prisma and SQL migrations; web: React). Keys in `evals/hard/holdout2.json` were
  frozen (73afd35) before the PRs were opened. Manual verdicts are in `evals/hard/manual2.json`.
- **Dataset:** LangSmith `reviewpilot-hard2`, experiment `hard2-A-297e5482`. Config: Haiku 5.5
  for every role, 3 agents, max_retries 2. 3 runs per PR, all 36 with status success. Every run
  was routed to all three agents. Nothing was posted.

| By type (12 instances each) | Caught | Vague | Missed |
|---|---|---|---|
| Performance and migration (fix 1's target) | 1 | 0 | 11 |
| Cross file: callers and fields (fix 2's target) | 0 | 2 | 10 |

| PR | Branch | Type | Bug result (reps 1, 2, 3) | False | Valid | Avg cost | Avg time |
|---|---|---|---|---|---|---|---|
| #28 | merchant-orders-items | N+1 | missed, missed, missed | 1 | 0 | $0.0028 | 15.0 s |
| #29 | usage-digest | N+1 | caught, missed, missed | 1 | 3 | $0.0026 | 13.7 s |
| #30 | merchant-orders-lines | N+1 | clean | 0 | 0 | $0.0024 | 10.5 s |
| #31 | feature-overrides | broken caller | missed, vague, missed | 3 | 1 | $0.0024 | 10.3 s |
| #32 | one-based-pages | broken caller | missed, missed, missed | 0 | 0 | $0.0010 | 5.0 s |
| #33 | invoice-tax | broken caller | clean | 3 | 0 | $0.0030 | 11.7 s |
| #34 | total-cents | field mismatch | missed, vague, missed | 0 | 1 | $0.0006 | 3.8 s |
| #35 | mark-invoices-paid | field mismatch | missed, missed, missed | 6 | 2 | $0.0033 | 13.3 s |
| #36 | record-payments | field mismatch | clean | 6 | 2 | $0.0039 | 16.6 s |
| #37 | events-bigint | risky migration | missed, missed, missed | 2 | 0 | $0.0021 | 11.9 s |
| #38 | invoice-lines-fk | risky migration | missed, missed, missed | 1 | 0 | $0.0008 | 5.1 s |
| #39 | invoice-lines-constraint | risky migration | clean | 0 | 0 | $0.0015 | 11.7 s |

False and Valid count inline comments outside test files that are not a catch, over 3 runs.

- **Where the 23 misses and vague warnings stopped:** 8 no agent flagged it; 4 flagged the line
  for another reason; 7 had an inline comment on the line for another reason or only a vague
  warning; 4 were found by an agent and rejected by the judge (2 N+1 findings that named the per
  row queries, and 2 unawaited caller findings rejected as speculation about code not shown).
- **False alarms on clean twins:** 9 (#33: 3, #36: 6), the same count as hard set 1. 2 valid
  comments on #36: a later payment on an already paid invoice resets `paidAt`. That is a real
  but minor side issue I did not plan for. I counted those comments as valid. Both are minor but
  were rated major. Counting them as false would make clean twin false alarms 11 instead of 9.
- **Comments on buggy PRs:** 14 false and 7 valid. Recurring false ones: Prisma rejecting a
  number for a BigInt field (wrong), unchecked payment amounts from the internal api, and DB
  errors in a handler that already had unguarded DB calls.
- **Cost and time:** $0.0793 for 36 reviews (estimate $0.123), $0.0022 and 10.7 s per review on
  average, about 20k input tokens per review including cached reads. 4 of 36 reviews used a
  second round.
- **Budget:** eval spend is now $1.071 of the $2.00 cap (raised from $1.50 for the fix
  measurements).

### Holdout 2 is not fully blind for Fix 1 (added 2026-12-02)

The numbers above are the baseline, from before Fix 1, and are not affected. The data agent's
prompt was written after `docs/FIX_PLAN.md` had named the safe patterns that the clean twins use,
and it states them in general form (relation loaded up front, concurrent index, NOT VALID with
separate validation). Before writing it, Claude had also seen a few lines of holdout 2 verdicts
and results while adding the `paidAt` note, including the name of one holdout 2 migration file.
So a holdout 2 result for Fix 1, the clean twins above all, is not a fully blind measurement.

## Holdout set 2 after Fix 1 (config E, 2026-12-02)

Config E is the baseline config plus the `data` agent. Run at commit `5293242` (engine, prompts
and router as of `3c1775c`), with a clean working tree. LangSmith experiment `hard2-E-7b0acfbd`,
runs in `evals/results/hard2-E.jsonl`, verdicts in `evals/hard/manual2-E.json`. Same cases, rules
and models as the baseline; 3 runs per PR, all 36 with status success. Nothing was posted, and
the prompt, router, agents and judge were not changed after seeing results. Read this with the
blindness note above.

| Bug type (instances) | Baseline caught / vague | Fix 1 caught / vague |
|---|---|---|
| N+1 (6) | 1 / 0 | 2 / 0 |
| Risky migration (6) | 0 / 0 | 6 / 0 |
| Broken caller (6) | 0 / 1 | 0 / 1 |
| Field mismatch (6) | 0 / 1 | 0 / 0 |
| **All (24)** | **1 / 2** | **8 / 1** |

| Comments | Baseline | Fix 1 |
|---|---|---|
| False alarms on clean twins | 9 | 7 |
| Valid on clean twins | 2 | 3 |
| False on buggy PRs | 14 | 6 |
| Valid on buggy PRs, not a catch | 7 | 6 |
| Cost per review | $0.0022 | $0.0024 |
| Time per review | 10.7 s | 13.7 s |

- **All 8 catches came from the data agent.** It raised nothing else: no finding of its own on any
  clean twin or on the cross file PRs.
- **N+1 misses:** #28 was never routed to the data agent in any run. The query is unchanged and
  outside the hunks, so the diff has none of the router's patterns. On #29 rep 2 the data agent
  found the per account queries and the judge rejected the finding, which drops it silently.
- **Plan targets:** performance and migration caught 8 of 12 (target 6, met). "No new false alarm
  on the 2 clean twins" of this lane (#30, #39) is not met as written: they went from 0 to 2, one
  naming comment from quality on #30 and one wrong `SET LOCAL lock_timeout` comment from
  correctness on #39 (`db/migrate.ts` runs each file in a transaction). Neither is from the data
  agent, whose prompt cannot affect those two agents.
- **Not caused by the data agent:** the drops in false comments (twins 9 to 7, buggy PRs 14 to 6)
  and the lost vague warning on #34 come from agents and a judge that did not change. Treat them
  as run to run variation.
- **Time:** about 3 s more per review, above the plan's 0 to 2 s.
- **Judgment calls**, scored as the baseline scored the same kind of comment:
  1. #35 and #36, "unknown invoice is only logged" (4 comments): false, as for the one baseline
     comment of this kind. If valid, twin alarms are 5 and false comments on buggy PRs 4 (the
     baseline's 9 would be 8).
  2. #36 `paidAt` (3 comments): valid, as decided earlier. If false, twin alarms are 10 against
     the baseline's 11.
  3. #31 rep 1: vague, not caught. It says unawaited callers would always pass the gate but never
     names `overage.ts` or unbilled overage. If caught, the total is 9 and 0 vague.
- **Scoring note:** `evals.hard score` does not list a comment that the regex counted as a catch,
  even where the manual verdict demoted it. The comment counts above are from the verdict files.
- **Regression check:** run afterwards, see below.
- **Budget:** $0.0867 for 36 reviews (estimate $0.160). Eval spend is now $1.158 of $2.00.

### Regression check on the Stage 9 holdout (config E, 1 rep, 2026-12-02)

Commit `71ad52b` (engine as of `3c1775c`), LangSmith experiment `stage9-E-654d3653`, runs in
`evals/results/E.jsonl`. Baseline is config A on the same 10 PRs, shown as its range over 3 reps.

| Metric | Baseline (A) | Config E |
|---|---|---|
| Bugs caught | 28 of 28 every rep | 28 of 28 |
| False positives | 4 to 8 | 3 |
| on the 3 clean PRs | 1 to 2 | 1 |
| extra on buggy PRs | 3 to 6 | 2 |
| Cost per review | $0.0024 | $0.0025 |
| Time per review | 11.1 s | 18.4 s |

No PR was routed to the data agent, so this checks that Fix 1 leaves reviews without data code
alone (routing 10 of 10). It says nothing about the data agent's noise on ordinary PRs. The extra
time cannot come from the data agent, which never ran; its cause was not investigated. Eval spend
is now $1.183 of $2.00.

## Holdout set 2 after Fix 2 (config F, 2026-12-03)

Config F is config E plus the context step. Run at commit `2e90f35` with a clean working tree.
LangSmith experiment `hard2-F-ad740bcb`, runs in `evals/results/hard2-F.jsonl` (each keeps its
references blocks), verdicts in `evals/hard/manual2-F.json`. Same cases, rules and models; 3 runs
per PR, all 36 with status success. Nothing was posted, and the prompts, router, agents, judge and
context step were not changed after seeing results.

Before the paid run, only the context step was run on hard set 1 #19: its 1,660 character block
held the broken line in `shop/orders/cart.py`.

**Not blind.** The context step follows the name rules in `docs/FIX_PLAN.md`, and that plan was
written knowing the holdout 2 cases (it names two of the clean twins). The four kinds of name it
looks for match the four cross file shapes. Claude did not open the holdout 2 keys, verdicts or
detailed results while building it, but read the plan and the roadmap's summary numbers. Treat the
cross file result as an upper bound until it is repeated on new cases.

| Bug type (instances) | Baseline caught / vague | E caught / vague | F caught / vague |
|---|---|---|---|
| N+1 (6) | 1 / 0 | 2 / 0 | 3 / 0 |
| Risky migration (6) | 0 / 0 | 6 / 0 | 6 / 0 |
| Broken caller (6) | 0 / 1 | 0 / 1 | 6 / 0 |
| Field mismatch (6) | 0 / 1 | 0 / 0 | 6 / 0 |
| **All (24)** | **1 / 2** | **8 / 1** | **21 / 0** |

| Comments | Baseline | E | F |
|---|---|---|---|
| False alarms on clean twins | 9 | 7 | 11 |
| of those, on the cross file twins (#33, #36) | 9 | 5 | 7 |
| Valid on clean twins | 2 | 3 | 2 |
| False on buggy PRs | 14 | 6 | 9 |
| Valid on buggy PRs, not a catch | 7 | 6 | 3 |
| Cost per review | $0.0022 | $0.0024 | $0.0033 |
| Time per review | 10.7 s | 13.7 s | 13.2 s |

False comments per PR: #28 1, #29 2, #30 4, #33 1, #35 3, #36 6, #37 3. #31, #32, #34, #38 and #39
had none outside the catches (test files count neither way).

- **Retrieval:** all 12 cross file runs had the broken code in the references the agents and judge
  got: the `overage.ts` call (#31), `admin/reports.py` starting at page 0 (#32), `OrderRow.tsx` and
  `types.ts` reading `total` (#34), and `amount_cents` in `events.py` (#35). On #32 the web
  client's `page=0` was never retrieved; the catch rests on the admin report.
- **Plan targets:** cross file caught 12 of 12 (target 6) and retrieval 12 of 12 (target 10), met.
  Cost at most $0.006 per review, met. New false alarms on the 2 cross file twins: 7 against the
  baseline's 9, so within the target as written, but 2 more than config E.
- **N+1:** #28 is still never routed to the data agent. #29 is 3 of 3 (E: 2 of 3).
- **Clean twins got noisier than in E** (7 to 11), mostly #30 (1 to 4: auth and missing test
  comments). With 3 runs per PR the cause is not established.
- **References size** (characters, cap 12,000): 648 to 5,185 per agent block, at most 6,411 for the
  judge. About 20k input tokens per review against 15k for E.
- **Judgment calls** (each as scored here, with what changes if decided the other way):
  1. #30 (2) and #28 (1) "no authentication or ownership check": false, the api had none before.
     If valid: twin alarms 9, false on buggy PRs 8.
  2. #30 "list endpoint has no test" (2): false. If valid: twin alarms 9.
  3. "Unknown invoice is only logged" (#36: 2, #35: 1): false, as before. If valid: twin alarms 9,
     false on buggy PRs 8.
  4. #36 `paidAt` (2): valid, as decided earlier. If false: twin alarms 13.
  5. #36 `amount_cents` column is 32 bit (1): false, all billing money columns are, including the
     invoice total being paid. If valid: twin alarms 10.
  6. Two extra comments the regex counted as catches, scored false: #35 rep 1 (Prisma BigInt
     claim) and #29 rep 3 (one failed aggregate stops the run). If valid: false on buggy PRs 7.
  7. #29 rep 2 line 13 (correctness: unbounded concurrent aggregates can exhaust the pool) counted
     as a second catch, not a comment. It changes no total.
- **Not run:** the Stage 9 regression check for config F.
- **Budget:** $0.117 for 36 reviews (estimate $0.253). Eval spend is now $1.300 of $2.00.

### Regression check on the Stage 9 holdout (config F, 1 rep, 2026-12-03)

Commit `398bc5a`, clean tree, LangSmith experiment `stage9-F-a9ce97d2`, runs in
`evals/results/F.jsonl`. 27 of 28 caught, 5 false positives (0 on clean PRs, 5 extra on buggy
PRs), routing and trajectory 10 of 10, $0.0024 and 11.8 s per review, $0.024 in total.

- **The references were empty on all 10 PRs.** They only add new files, so the diff already shows
  everything. First round input tokens equal those of configs A and E. This run checks that the
  step does no harm when it has nothing to add; it says nothing about noise from references.
- **The miss:** #12 `reset_client` has no test. Quality raised it, and validate dropped it as a
  duplicate of a security finding on the same line. That dedupe rule predates fix 2.
- **Budget:** eval spend is $1.324 of $2.00.
