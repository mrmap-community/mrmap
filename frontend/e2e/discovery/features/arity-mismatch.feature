# Discovery case #4 of #1691: a step definition which cannot receive the table.
#
# The other half of the Data Table contract, and the half native discovery DOES
# see: when a scenario writes a table below a step whose function has no
# parameter for it, the table is not asserted, it is thrown away. `bddgen`
# compares the invocation shape of every generated step with the arity of its
# definition (`arityCheck`, on by default) and exits with "Found step
# definitions with incorrect arguments", naming the pattern and its file.
#
# `discovery/steps/arity.ts` defines the step below with one argument too few.
# It is the shape a #1692 form step would regress into, so the case is kept.

@discovery:bad-arity
Feature: A definition which cannot receive the table of a scenario
  The generator compares the invocation shape with the function signature.

  Scenario: A step is written with a table its definition ignores
    Given a step which is given a table it cannot read:
      | field | value |
      | Title | WMS1  |
