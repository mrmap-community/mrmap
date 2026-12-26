# Issue #947 in the Gherkin layer (#1695): the record show pages, the list and
# its MAP view, the service explorer and the viewer must survive the valid,
# EMPTY and absent geometry of the seed without the uncaught "Invalid GeoJSON
# object." error. The watch over both faces of that error — the console message
# and the uncaught exception — is attached per scenario in `support/fixtures.ts`
# and read by `Then no invalid GeoJSON was reported`; the Leaflet controls are
# observed by the adapter, whose documented map exception owns the only class
# selectors of this gate.

@smoke
Feature: Maps over the mixed geometries
  No map surface of the SPA throws the GeoJSON error, and the usable map the
  issue asks for stays usable through toggling, zooming and the area query.

  Scenario Outline: The show page of the <case> record renders without a GeoJSON error
    Given the acceptance stack answers
    When I open the deep link "<link>"
    Then I should see "<title>"
    And no invalid GeoJSON was reported

    Examples:
      | case           | link               | title                       |
      | valid polygon  | dataset show       | {seed.dataset.title}        |
      | EMPTY geometry | dataset show empty | {seed.dataset.title.empty}  |
      | absent geometry | dataset show absent | {seed.dataset.title.absent} |

  Scenario: The list names the empty and the absent record honestly
    Given the acceptance stack answers
    When I open the dataset list screen
    Then I should see "{seed.dataset.title.empty}"
    And I should see "No extent recorded"
    And no invalid GeoJSON was reported

  Scenario: The list map view toggles, zooms and keeps its map usable
    Given the acceptance stack answers
    When I open the dataset list screen
    When I toggle the map view of the list
    Then the map is rendered
    When I zoom the map in 2 times
    And I zoom the map out 1 time
    Then the map reports the datasets on the page
    And no invalid GeoJSON was reported

  Scenario: The service explorer keeps its map over SEARCH THIS AREA
    Given the acceptance stack answers
    When I open the deep link "service explorer"
    Then the map is rendered
    When I search this area
    Then the map is rendered
    And no invalid GeoJSON was reported

  Scenario: The viewer boots a usable map
    Given the acceptance stack answers
    When I open the deep link "viewer"
    Then the map is rendered
    And no invalid GeoJSON was reported
