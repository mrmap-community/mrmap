# The portal search journey (#1034) as an executable business scenario, and the
# first smoke scenario of the harness (#1689). No uuid, no selector and no
# timeout appears below: the named values come from helpers/fixtures.ts and the
# waiting belongs to the step layer (#1687 invariant 2).

@smoke
Feature: Portal search over the seeded catalogue
  The portal search answers with dataset metadata and services side by side,
  and it does so without a single refused request.

  Scenario: The seeded dataset is found by its title
    Given the acceptance stack answers
    When I open the search screen
    And I search for "{seed.dataset.searchterm}"
    And I expand the results of DatasetMetadataRecord
    Then I should see "{seed.dataset.title}"
    And every API call of the scenario is answered below 400

  # The accordion journey of #1034 migrated from the plain spec suite
  # (#1695): the groups list the seeded records side by side, the search term
  # filters them and the cleared term returns them.

  Scenario: The result groups list the seeded records side by side
    Given the acceptance stack answers
    When I open the search screen
    When I expand the results of DatasetMetadataRecord
    Then I should see "{seed.dataset.title}"
    And I should see "{seed.dataset.title.empty}"
    And I should see "{seed.dataset.title.absent}"
    When I expand the results of WebMapService
    Then I should see "{seed.wms.title}"
    And every API call of the scenario is answered below 400
    And no error alert appears

  Scenario: A search term filters the results and clearing returns them
    Given the acceptance stack answers
    When I open the search screen
    When I expand the results of DatasetMetadataRecord
    When I search for "{seed.dataset.searchterm}"
    Then I should see "{seed.dataset.title}"
    But I should not see "{seed.dataset.title.empty}"
    When I clear the search field
    Then I should see "{seed.dataset.title.empty}"
    And no error alert appears
