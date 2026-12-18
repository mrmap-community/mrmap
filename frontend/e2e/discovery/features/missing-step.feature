# Discovery case #1 of #1691: a step text no definition answers.
#
# `bddgen` answers this with "Missing step definitions: 1" and a ready-made
# snippet, and exits non-zero — which is what makes a typo in a feature file a
# red check instead of a scenario which silently asserts nothing. The step below
# has no definition ON PURPOSE; `discovery/check.mjs` runs this file alone
# (--tags) and requires that message. If a definition for it is ever added, the
# case stops demonstrating anything and must be deleted, not left green by
# accident.

@discovery:missing-step
Feature: A step which no definition answers
  The generator reports it and the run never starts.

  Scenario: A feature file invents a step
    Given a step which is deliberately left undefined
