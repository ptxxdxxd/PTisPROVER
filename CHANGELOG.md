# Changelog

Solver budgets are counted in Z3 resource units, so a release that changes the pinned
`z3-solver` can change which questions are decided. Such releases say so here.

## 0.1.0 - 2026-12-28

First tagged release. Pins `z3-solver` 5.4.1.0.

`ptisprover check` reads a TOML or JSON rubric and reports:

- whether a perfect score is reachable, and which requirements conflict if not
- the highest score an outcome can get while breaking each invariant
- criteria that never pay or always pay, and penalties that always or never fire
- criteria that pay whenever another one does
- variables where improving the output can lower the score, for those that declare `better`

`ptisprover diff` compares two versions of a rubric: the largest rise and fall in score, and
whether any outcome that keeps the invariants is affected.

Changes since the repository was published on 2026-11-18:

### Added

- The `better` key on variables, and the perverse-incentive check it turns on.
- `ptisprover diff`, and `diff_scores` in Python.
- `examples/research_report.toml`, a rubric that costs a report 0.3 for stating more facts.
- Tests on macOS and Windows. Reports there match the Linux ones, work units included.

### Fixed

- Ctrl-C during a query was reported as "could not decide within the budget", and the run went on
  to the next query. It now stops with exit code 130.
- A full disk or closed pipe behind standard output exited 4, the code for a bug in this tool. It
  now exits 3.
