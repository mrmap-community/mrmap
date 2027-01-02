# The generic record actions of issue #1692: one set of steps drives create,
# open and delete for every resource the mapping in `support/paths.ts` grants
# them. The keyword is the resource the harness proves full CRUD on — its
# `ListWithDialogs` screen offers a create dialog, an edit dialog and a delete
# button, and its records are plain enough to drive end to end. The steps are
# resource-neutral; nothing here is a "keyword" step — a resource which offers
# none of these operations is refused by the mapping gate, not by a locator
# which would silently wait for a control nobody rendered.
#
# The record the scenario creates is named by a `{{uniqueName}}` resolved at
# run time and then referred to anonymously ("the record I created"), so two
# nightly runs against one database cannot collide, and the record the scenario
# did not delete is removed deterministically by the After hook of #1692 over
# the API. Every browser mutation is closed by two independent observations:
# the notification the page shows *and* the state the API reports afterwards.

@smoke
Feature: The keyword record lifecycle through the generic CRUD steps
  A record is created, opened, deleted and gone — through the live controls,
  verified outside the browser.

  Scenario: A keyword is created, opened, deleted and gone
    Given the acceptance stack answers
    When I open the list of keyword
    When I create a record of keyword with values:
      | field   | value          |
      | Keyword | {{uniqueName}} |
    Then the notification confirms the record was created
    And the record still exists
    When I open the record I created of keyword
    Then the "edit" dialog of the record I created of keyword is open
    When I delete the record I created of keyword
    Then the notification confirms the record was deleted
    And the list of keyword holds no record I created
    And the record is gone

  Scenario: The keyword create form refuses a submit with an empty required field
    Given the acceptance stack answers
    When I open the create form of keyword
    When I submit the create form of keyword
    Then the create form of keyword marks the field "Keyword" invalid
    And no write request was sent
