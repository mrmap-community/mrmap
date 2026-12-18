# The generic screen layer of issue #1690: one set of steps, three resource
# families. Nothing here names a route, a class or an index — a step names a
# resource and a business action, and `support/paths.ts` plus `support/adapters/
# ui.ts` decide what that means on screen.
#
# The three families are the ones whose screens differ: the service datagrid
# (WMS, CSW), the metadata explorer (dataset) and a term list (keyword,
# language). All of them run through the same steps and the same adapter, which
# is the acceptance criterion "≥3 distinct current resources resolved by one
# generic table".
#
# Every assertion below is a native, auto-retrying Playwright assertion on a
# strict locator: a control which renders late is waited for, and a control which
# is present twice is an error rather than a silent pick. The runner keeps the
# screenshot and the trace of a red step (#1688 evidence rule).

@smoke
Feature: Resource screens through one generic adapter
  The seeded records open, act and re-render in both languages.

  Scenario Outline: The <resource> list offers its records and their actions
    Given the acceptance stack answers
    When I open the list of <resource>
    Then the list answers with rows
    And the list shows the record named "<record>"
    And the record "<record>" of <resource> offers the "<opens>" action
    And no error alert appears

    Examples:
      | resource | record                   | opens  |
      | wms      | {seed.wms.title}         | show   |
      | dataset  | {seed.dataset.title}     | select |
      | keyword  | {seed.keyword}           | edit   |

  Scenario: A service record opens its show screen
    Given the acceptance stack answers
    When I open the list of wms
    And I open the record "{seed.wms.title}" of wms
    Then I should see "{seed.wms.title}"
    And no error alert appears

  Scenario: A term record opens its edit dialog, identified by its own title
    # The dialog is found by the accessible title the app gives it — the action
    # word plus the record the scenario names — not by being "a dialog": the
    # sole dialog of another record, or a second dialog above it, would still
    # leave the intended target unproven (#1690 review, finding 2).
    Given the acceptance stack answers
    When I open the list of keyword
    And I open the record "{seed.keyword}" of keyword
    Then the "edit" dialog of the record "{seed.keyword}" of keyword is open
    And no error alert appears

  Scenario: Selecting an explorer result marks that row as the selected one
    # The explorer opens no record screen: its row action selects the record for
    # the coverage map, and the assertion observes the state the application
    # renders for it — through the same generic steps as the datagrid screens.
    Given the acceptance stack answers
    When I open the list of dataset
    And I open the record "{seed.dataset.title}" of dataset
    Then the record "{seed.dataset.title}" of dataset is selected
    And no error alert appears

  Scenario: Two resource families answer the same step definitions
    # The reuse criterion of #1691, demonstrated in one flow instead of in a
    # table: the two resources below belong to different screen families — the
    # service datagrid and the metadata explorer — and not one step in this
    # scenario is written for either of them. Each step text is defined exactly
    # once in `steps/`; what "the list" means is decided by `support/paths.ts`
    # and the adapter for the resource the scenario names, and the shape of the
    # table below by `support/dataTable.ts` alone. A second resource family
    # therefore costs no second vocabulary, which is the
    # only thing a bounded grammar is worth (#1692 adds the create flow over the
    # same steps, #1693 the asynchronous assertions).
    Given the acceptance stack answers
    When I open the list of wms
    Then the list answers with rows
    And the list shows the record named "{seed.wms.title}"
    When I open the record "{seed.wms.title}" of wms
    Then the screen shows the field values:
      | field | value            |
      | Title | {seed.wms.title} |
    When I open the list of dataset
    Then the list answers with rows
    And the list shows the record named "{seed.dataset.title}"
    When I open the record "{seed.dataset.title}" of dataset
    Then the record "{seed.dataset.title}" of dataset is selected
    And no error alert appears

  Scenario: A list-level action is a control of the screen, not of a row
    # `EXPORT` belongs to the toolbar of the list, which renders outside the
    # table; the row locators stay the only way to a record.
    Given the acceptance stack answers
    When I open the list of wms
    Then the list of wms offers the "export" action

  Scenario: The language control of the app bar changes what the screen renders
    # The switch goes through the language menu of the app bar — the only path
    # which reaches `i18nProvider.changeLocale` — and the scenario asserts the
    # label which changed. Writing the locale into localStorage would leave the
    # rendered labels untouched (#1690 review, finding 3).
    Given the acceptance stack answers
    When I open the list of language
    Then the language control of the app bar reads english
    And the list of language offers the "export" action
    When I switch the language to deutsch
    Then the language control of the app bar reads deutsch
    And the list of language offers the "Exportieren" action
    And no error alert appears
