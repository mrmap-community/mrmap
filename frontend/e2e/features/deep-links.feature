# The deep links of #941 and the SPA route behind a proxied prefix (#1036) as
# Gherkin scenarios (#1695). The routes live in the `DEEP_LINKS` table of
# `support/paths.ts` — the feature names each link by its business name only.
# What stays a plain spec: the per-asset content-type assertions of the same
# tests are network-level facts, not states a business reader observes
# (README "Plain Playwright specs").

@smoke
Feature: Deep links boot the built SPA
  An anonymous hard navigation to a deep route answers 200 at the edge and
  boots the app to its login form — the original symptom of #941 was a page
  that stayed on "Loading…" forever, and #1036 that a proxied prefix shadowed
  the SPA route.

  Scenario Outline: Hard navigation to the <link> boots the app
    Given I am an anonymous user
    When I open the deep link "<link>"
    Then the document is answered at the edge with 200
    And the login form is shown

    Examples:
      | link               |
      | dataset record     |
      | dataset show       |
      | dataset create     |
      | wms create         |
      | csw harvesting job |
      | background process |
      | csw client         |
