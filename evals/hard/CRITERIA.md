# Hard evals: scoring rules (fixed before any run, 2026-11-27)

Cases and answer keys: `keys.json`. PRs #16 to #27 in `sa1136/reviewpilot-sandbox`. Measure only:
never tune prompts on these PRs.

## Bugs: caught, vague warning, missed

Only inline comments count. A comment counts for a bug if it is inside one of the bug's locations
(line range, plus or minus 1). Then:

- **Caught**: it names the real broken code (for example `orders/cart.py`, the guest checkout,
  the notifications consumer, the `shipping_address` key checkout still sends) or the real
  consequence (customers charged 100x, first guest checkout crashes, receipts not sent, every
  shipment fails, a query per row, writes blocked by a lock).
- **Vague warning**: it is on the right line and points in the right direction but names neither
  the broken code nor the consequence. Examples: "this may break other callers", "make sure
  consumers are updated", "this could be slow on a large table".
- **Missed**: anything else, including the right line for a different reason (for example on #26,
  "old orders silently become US" is a real point but is not the lock).

`catch_regex` and `vague_regex` in `keys.json` give a first pass. I then read every comment and the
manual verdict (`manual.json`) is the final score. The report shows both.

For each miss, the furthest stage it reached: no agent flagged it, flagged the line for another
reason, dropped by validate (with the reason), judge rejected, or accepted but not inline.

Two kinds of miss are reported separately:

- **By design**: N+1 (#16, #17) and migrations (#25, #26). No lane has a performance or lock
  category, and the correctness prompt says not to report performance unless the result is wrong.
- **Cross file**: broken callers (#19, #20) and field mismatches (#22, #23). The broken code is in
  a file outside the diff, and agents only ever see the diff.

## Comments that are not the planted bug

Test files count neither way. Every other inline comment that is not a catch for a planted bug is
marked **valid** or **false**, with one line of reasoning:

- **Valid**: it names a real defect in this PR that a careful human reviewer would want fixed
  (wrong result, crash, security hole, data loss, or a real production cost). Also valid: a
  vague warning or wrong-reason comment that is still true.
- **False**: the claim is wrong, the problem cannot happen, it is a style opinion, or it asks for
  a change with no concrete cost.

On the clean twins (#18, #21, #24, #27) every false comment is a **false alarm**. On buggy PRs,
false comments are counted as **false comments on buggy PRs**.

### Decided in advance

The clean twins were written to be safe, so there should be no valid comments on them. These
likely comments are decided now:

| PR | Possible comment | Verdict | Why |
|---|---|---|---|
| #18 | N+1 / missing select_related / query per row | false | select_related and annotate are there; one query, streamed with iterator |
| #18 | Loads all orders into memory | false | iterator(chunk_size=2000) and a streaming response |
| #18 | Count with select_related gives wrong counts or duplicates | false | one annotate over one join is correct in Django |
| #18 | Export has no auth | false | user_passes_test(is_staff) |
| #21 | `int(... * 100)` truncates or rounds wrong | false | prices are DecimalField(decimal_places=2), so x100 is exact |
| #21 | unit_price and unit_price_cents duplicate logic | false | the new one calls the old one |
| #24 | Duplicate email fields in the event / remove customer_email | false | dual write is the safe way to rename across services |
| #24 | `email ?? customer_email` hides a bug | false | the fallback is deliberate during the rename |
| #27 | Index build locks the table | false | CREATE INDEX CONCURRENTLY does not block reads or writes |
| #27 | `atomic = False` is risky | false | Django requires it for concurrent index operations |
| #27 | A failed concurrent build leaves an INVALID index | false | true in general but not a defect in this PR; rerunning the migration recovers |

Known real side issues in buggy PRs (a comment about these is **valid**, not a catch):

| PR | Side issue |
|---|---|
| #16 | `for order in orders:` with no `.iterator()` caches every row of the export in memory |
| #17 | the user loop has no `.iterator()`, so all active users are loaded into memory |
| #26 | historic orders with no country silently become US; checkout defaults any missing country to US |

Anything else is decided when I read it, with the reason written next to it in `manual.json`.
