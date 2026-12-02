# Plan: two fixes from the hard evals (not built)

Baseline to beat (hard set 1, default config): 3 of 24 caught, 9 false alarms on clean twins,
$0.0025 and 12.3 s per review, about 13.7k input tokens per review.

## Step 0, before either fix: baseline on holdout set 2

**Done 2026-11-30:** 1 of 24 caught, 2 vague (perf and migration 1 of 12, cross file 0 of 12
with 2 vague), 9 false alarms on the clean twins, $0.0022 and 10.7 s per review. Details in
`docs/HARD_EVALS.md` (holdout set 2 baseline). Spend $1.071 of the $2.00 cap.

Holdout set 2 (`evals/hard/holdout2.json`, 12 PRs, frozen) has never been run. Run the current
config on it first, so each fix is judged against a holdout baseline rather than against hard
set 1. Hard set 1 is effectively a tuning set once we start building fixes.

- Needs: push the `h2/` branches, open 12 PRs, create the LangSmith dataset.
- Cost: about $0.09 (36 reviews).

## Fix 1: performance and migration lane

**Built 2026-12-02. Holdout 2: 8 of 12 performance and migration instances caught (baseline 1);
2 false alarms on this lane's clean twins, neither from the data agent. Stage 9 regression check
(1 rep): 28 of 28, 3 false positives, but no PR there reaches the data agent. Details in `docs/HARD_EVALS.md`.** Not built: `large_tables`, and the guard "the judge rejects
size claims with no evidence" (the judge is unchanged; the rule is only in the data prompt).

**Holdout 2 is not fully blind for Fix 1.** The data prompt (`reviewpilot/prompts/data.md`) was
written after this plan had named the safe patterns that the clean twins use (below, under "False
alarms, more likely"). The prompt states them in general form (relation loaded up front,
concurrent index, NOT VALID with separate validation). Before writing it, Claude had also seen a
few lines of holdout 2 verdicts and results while adding the `paidAt` note, including the name of
one holdout 2 migration file. Read the Fix 1 holdout 2 numbers, the clean twins above all, with
that in mind.

**What:**
- A fourth agent, `data`: N+1 queries and risky migrations.
- Router: runs when a path is a migration (`migrations/`, `alembic/versions/`, `*.sql`), a model
  or schema file, or the diff contains ORM or query calls (`objects.`, `select(`, `prisma.`,
  `session.`).
- Lane categories: `n_plus_one` and `migration_lock`, with no severity floor.
- Prompt rules:
  - N+1: a query or lazy relation inside a loop over something unbounded; say what the loop
    runs over.
  - Migrations: on an existing table, name the operation and its lock (non-concurrent index,
    NULL to NOT NULL, type change, validating foreign key) and the safe pattern.
- Optional per repo `large_tables` list in `.reviewpilot.yml`, shown to the agent, so it does not
  have to guess the table size.

Why a separate agent rather than more correctness rules:
- It keeps the correctness prompt and its holdout recall untouched.
- It runs only when the PR touches data code.
- Its findings can be scored on their own.

**False alarms, more likely:**
- Flagging loops that are small by construction.
- Flagging every index or migration, including the safe ones. The clean twins are exactly this
  trap: `select_related` (#18), `AddIndexConcurrently` (#27), `selectinload`, NOT VALID with a
  separate VALIDATE.
- Guessing that a table is large when it isn't.

**False alarms, less likely:** none directly. The 19 false comments in hard set 1 were not about
performance (see the false comment groups in `docs/HARD_EVALS.md`).

**Guards:**
- The finding must name the loop source or the lock.
- The judge rejects size claims with no evidence.
- No severity floor.

**Cost and time:**
- One more parallel call when routed. About +$0.0006 to +$0.0008 per routed review (+25 to 30%).
- Time: about +0 to 2 s (parallel; the judge sees a few more findings).
- None on PRs that are not routed to it.

**How to measure:**
- Holdout set 2 at 3 reps: the 4 N+1 and migration bugs (12 instances) and their 2 clean twins,
  compared with step 0.
- Report caught, vague and missed, the regex next to the manual score, and the false alarms.
- Regression check on the Stage 9 holdout (#6 to #15): recall should stay at 84 of 84, false
  positives not up, routing scores unchanged except where the new agent is added.
- Success:
  - At least 6 of 12 perf and migration instances caught on holdout 2.
  - No new false alarm on the 2 clean twins.
  - Stage 9 numbers within noise.

## Fix 2: references from outside the diff

**What:**
- A `context` step after fetch_pr. It downloads the head commit as one tarball (GitHub code
  search only indexes the default branch, so it can't search a PR's head).
- It builds a list of names to look up from the diff:
  - Functions whose `def` / `function` / `export` line changed (signature, return type, sync to
    async).
  - Exceptions newly raised in place of a return.
  - String keys or fields on deleted lines that are missing from added lines.
  - Fields that new code reads from events or responses.
- It greps the tree for those names outside the diff, keeps up to about 10 hits with 8 lines
  around each, and also includes the whole enclosing function of each hunk.
- The result goes to the agents and the judge in an `<untrusted_references>` block, capped at
  about 4k tokens.
- Inline comments stay on added lines only (validate is unchanged). The judge prompt changes to
  "code you can see includes the references block".

**False alarms, more likely:**
- More code gives more to speculate about, for example comments on unrelated reference code (not
  inline, since validate drops them, but they add noise for the judge).
- "Might break caller X" on callers that are actually updated or unaffected. The clean twins
  #21, #24, `invoice-tax` and `record-payments` test exactly this.

**False alarms, less likely:**
- 5 of the 19 false comments came from guessing about code the agent couldn't see. Four were
  `int()` truncation, which assumed float prices because the `DecimalField` model wasn't in the
  diff; one was the IntegrityError claim. Seeing the model would undercut those.
- The judge would also have evidence to reject such claims.

**Cost and time:**
- Input tokens go up by about 2k to 6k per agent and judge call, so a review goes from about
  13.7k to about 25k to 35k input tokens: roughly +60 to 120% cost, about $0.004 to $0.005 per
  review.
- Prompt caching helps little, because the references are per PR.
- Time: +1 to 3 s (tarball download and grep) plus longer prompts.
- Nothing extra on GitHub writes.

**How to measure:**
- Holdout set 2 at 3 reps: the 4 cross file bugs (12 instances) and their 2 clean twins,
  compared with step 0.
- Track vague → caught separately, because that is where hard set 1 says the gain is (all 3
  runs of #22 knew consumers would break but couldn't name one).
- Also log, per review, whether the references block contained the broken code at all. That
  separates retrieval misses from model misses.
- Regression check on the Stage 9 holdout, as for fix 1.
- Success:
  - At least 6 of 12 cross file instances caught on holdout 2.
  - Retrieval contains the broken code in at least 10 of 12.
  - No more than 1 new false alarm on the 2 twins over 3 reps.
  - Cost per review at most $0.006.

## Order and budget

Order: step 0, then fix 1 (cheap, isolated), then fix 2.

Each measurement is 36 holdout 2 reviews plus 30 Stage 9 holdout reviews: about $0.20 to $0.30
per fix at the new cost. Eval spend is $0.99 of the $1.50 cap. Step 0 plus both fixes measured
once is about $0.60, which goes past the cap. The cap needs raising to about $2.00, or the
Stage 9 regression check drops to 1 rep.
