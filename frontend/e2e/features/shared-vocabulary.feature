# The acceptance criterion of #1691, made executable: two very different
# resources expressing one read flow with the *same* steps.
#
# The two rows differ in everything but the step list. `DatasetMetadataRecord`
# renders the metadata explorer - a result list beside a coverage map, no table
# at all - and `WebMapService` renders the react-admin datagrid with its loading
# skeleton. Neither shape is named below, and no screen name of
# `support/paths.ts` is used: the resource is a **parameter of a generic step**
# (`When I open the list of {word}`), which is the shape #1687 invariant 1 asks
# for and what the BDD-STEP-004 half of `scripts/bdd_steps.py` enforces. The
# adapter behind `Then the list answers with rows` reads the shape from the
# route (`support/paths.ts`) and picks the row contract of that screen.
#
# `python3 scripts/bdd_steps.py --format markdown` prints the catalog: every
# step below is a reused one, with the example lines that already used it.

@smoke
Feature: One vocabulary reads two different resource families
  A service and a metadata record are read through identical sentences, so a
  third resource costs an Examples row and not a new step.

  Scenario Outline: The <resource> records are read through the generic steps
    Given the acceptance stack answers
    When I open the list of <resource>
    Then the list answers with rows
    And the list shows the record named "<record>"
    And no error alert appears

    Examples:
      | resource              | record                   |
      | DatasetMetadataRecord | {seed.dataset.title}   |
      | WebMapService         | {seed.wms.title}       |
