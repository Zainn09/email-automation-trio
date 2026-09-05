# Commit discipline

This repository uses **fine-grained commits**. The history is the
documentation — any commit, read alone, should tell you what changed and why.

## Rules

1. **One logical change per commit.** A new safety check, one CLI command,
   one dashboard widget, one doc — separate commits. Never "misc updates".
2. **Small commits beat clever commits.** If a change touches two concerns
   (e.g. feature + unrelated refactor), split it.
3. **Message format:**

   ```
   area: short imperative summary

   Why this change exists, in one or two sentences. What it enables or
   prevents. Skip the obvious.
   ```

   Areas used so far: `prospector`, `auditor`, `outreach`, `safety`,
   `scoring`, `copy`, `dashboard`, `cli`, `db`, `docs`, `tests`.
4. **Tests green before every commit:** `python scripts/selftest.py`.
   A commit that breaks the pipeline is a bug with extra steps.
5. **Commit after each working increment**, not at the end of the day.
   Between commits the tree can be dirty; each commit itself must stand alone.

## Reading the history

`git log --oneline` should read like a changelog of the system's behaviour,
newest first. If a commit message needs the diff to be understood, the
message is wrong.
