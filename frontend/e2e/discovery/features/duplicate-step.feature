# Discovery case #5 of #1691: the same pattern registered a second time.
#
# The failure nobody expects, because it cannot be seen in a file: a step is
# copied into another step file — a new screen gets its own `steps/*.ts`, an
# author pastes the generic assertion next to it — and the step registry simply
# keeps both definitions. Nothing in the vocabulary looks wrong. Only when a
# scenario matches the text does the runner say "Multiple definitions matched
# scenario step." and list both files, and which one a *runtime* pick would have
# been is luck. `discovery/steps/duplicate_a.ts` holds the original.

@discovery:duplicate-step
Feature: One pattern registered in two step files
  The registry keeps both copies and the match becomes a coin flip.

  Scenario: A step text is claimed twice
    Given a step which is registered in two files
