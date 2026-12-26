@smoke
Feature: Record lists of the built SPA
  Every acceptance screen opens against the seeded database and shows rows.

  Scenario Outline: The <screen> screen lists the seeded records
    Given the acceptance stack answers
    When I open the <screen> screen
    Then the list answers with rows
    And the list shows the record named "<record>"
    And no error alert appears

    Examples:
      | screen               | record                     |
      | dataset list         | {seed.dataset.title}     |
      | wms list             | {seed.wms.title}         |
      | csw list             | -                        |
      | keyword list         | -                        |
      | language list        | -                        |
      | harvesting list      | -                        |
      | background processes | -                        |

  # The sort contract of the lists (#943, #944, #1035) and the filter labels
  # (#945), migrated from the plain spec suite (#1695). The scenarios name the
  # request they are proven on, never its API path: the `{query.*}` table of
  # support/namedValues.ts owns the paths, the waiter owns the deadlines.

  Scenario: The Language list answers sorted and exports its rows
    Given the acceptance stack answers
    When I open the language list screen
    Then the list answers with rows
    And a get request matching "{query.sorted languages}" is answered below 400
    And every API call of the scenario is answered below 400
    When I export the current view
    Then a file is offered for download
    And no error alert appears

  Scenario: The Keyword list answers its sorted query
    Given the acceptance stack answers
    When I open the keyword list screen
    Then a get request matching "{query.sorted keywords}" is answered below 400
    And no error alert appears

  Scenario: The failed background processes view answers its sorted query
    Given the acceptance stack answers
    When I open the deep link "failed background processes"
    Then a get request matching "{query.sorted background processes}" is answered below 400
    And no error alert appears

  Scenario: The dataset list orders its records by title
    Given the acceptance stack answers
    When I open the dataset list screen
    Then I should see "{seed.dataset.title}"
    And the list orders "{seed.dataset.title.absent}" before "{seed.dataset.title}"
    When I sort by title descending
    Then a get request matching "{query.titles descending}" is answered below 400
    And the list orders "{seed.dataset.title}" before "{seed.dataset.title.absent}"

  Scenario: The dataset list exports the view where it is offered
    Given the acceptance stack answers
    When I open the dataset list screen
    Then I should see "{seed.dataset.title}"
    When I export the current view
    Then a file is offered for download
    And no error alert appears

  Scenario: ADD FILTER names its facets in human words
    Given the acceptance stack answers
    When I open the dataset list screen
    When I open the filter options
    Then I should see "boundingGeometry intersects"
    And I should see "Has geographic coverage"
    And I should see "Has licence"
    But I should not see "(undefined)"
