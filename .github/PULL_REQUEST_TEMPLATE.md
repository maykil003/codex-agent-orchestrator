<!--
One PR = one concern. Keep it reviewable: the invariant tests, the honest CI
state, and a description a maintainer can verify without guessing.
-->

## What this changes

<!-- 2-5 sentences. Behaviour, not file list. -->

## Why

<!-- The problem, the invariant it serves, or the issue it closes. -->

Closes #

## How it was verified

<!-- Paste real output: test counts, CLI runs, dashboard screenshots. -->

- [ ] `pytest -q -m "not network"` passes (full suite, not just new tests)
- [ ] `ruff check .` is clean
- [ ] Behaviour changes ship with tests; tests fail on `main` without this PR
- [ ] No secrets, tokens, or personal data in the diff
- [ ] Docs updated when config keys, commands, or public API changed

## Footprint

<!-- Which rung of the ladder (CONTRIBUTING.md)? Extend existing code is preferred. -->

- [ ] Extends existing code
- [ ] New CLI command / docs
- [ ] Plugin or example
- [ ] Config key
- [ ] New core surface (justify below)

## Notes for reviewers

<!-- What to look at first, known follow-ups, rollout concerns. -->