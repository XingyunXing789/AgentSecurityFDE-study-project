# Contributing

Thanks for your interest in this repository. It is **source-available,
non-commercial** software (PolyForm Noncommercial 1.0.0), so a few rules
keep contributions clean for everyone.

## What accepts external pull requests

- Documentation fixes and translations
- Test additions (new cases that fail today, or harden invariants)
- Example and demo improvements
- Clear bug fixes that do not change the public contract

## What does not accept external pull requests

- The commercial path: anything meant to become part of a paid or
  closed-source edition (enterprise integrations, auth backends, billing,
  multi-tenant logic). Commercial core development happens outside this
  public repository and external PRs will not be accepted for it.

## Terms for accepted contributions

By opening a pull request you confirm that:

1. Your contribution is your own original work (or you have the right to
   submit it).
2. You grant the repository author a non-exclusive, worldwide,
   royalty-free license to use, modify and distribute your contribution
   under this repository's license **and** under any future commercial
   license the author applies to the project (a lightweight CLA-in-PR
   statement; no separate signing step today).
3. You may be credited by name in release notes; tell us in the PR if you
   prefer a different attribution.

This avoids later disputes if the project ever ships a closed-source or
dual-licensed edition: accepted contributions can travel with it, and
your authorship stays recorded in git history.

## Process

- One logical change per pull request, with a short rationale.
- Run the test suite before submitting: `python -m unittest discover -s tests`
- Keep the codebase English-only; follow Conventional Commits semantics
  in your PR title (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`).
