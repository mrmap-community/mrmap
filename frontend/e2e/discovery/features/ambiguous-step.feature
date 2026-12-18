# Discovery case #2 of #1691: two definitions which both answer one step text.
#
# The definitions live in `discovery/steps/ambiguous.ts` and are written on
# purpose: one as a cucumber expression, one as the regular expression it
# overlaps. The interesting part is that neither of them is wrong on its own and
# the runner would happily pick the first one — which makes a scenario whose
# assertion is decided by the load order of two files. `bddgen` refuses it with
# "Multiple definitions matched scenario step." and lists both files with their
# line, which is why the same text must never be claimed twice (#1688: one
# authoritative implementation per business rule).

@discovery:ambiguous-step
Feature: Two definitions which both match one step
  The generator refuses the ambiguity instead of picking one.

  Scenario: A step text belongs to two patterns
    Given the wms record "{seed.wms.title}" is opened
