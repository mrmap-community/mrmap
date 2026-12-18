# Discovery case #3 of #1691: a Data Table with the wrong columns.
#
# This case is the boundary of native discovery, and it is written down because
# a reader has to know it: a table is a step ARGUMENT, not part of the step text,
# so no Gherkin-level matching can see it. The generator answers this scenario
# exactly like a well-formed one — which is precisely why the shape of a table
# has to be validated by the step that consumes it (`support/dataTable.ts`, read
# by `Then the screen shows the field values:`) and proved red by
# `specs/step-contract.spec.ts`. `discovery/check.mjs` asserts that this case
# GENERATES CLEANLY, so the moment anyone claims a table is checked at discovery
# time, the check says otherwise.
#
# The header below names a column the step does not read: "name" instead of
# "field". At runtime the step reports the row and the columns it needs.

@discovery:data-table
Feature: A Data Table which the consuming step cannot read
  Discovery cannot see it; the step must.

  Scenario: A feature file renames a column of a field table
    Given the seed data is visible to me
    Then the screen shows the field values:
      | name  | value            |
      | Title | {seed.wms.title} |
