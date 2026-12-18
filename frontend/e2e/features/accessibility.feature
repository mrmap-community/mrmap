# The machine accessibility audit of #1875: WCAG 2.2 A/AA as axe-core can
# detect it automatically, over the states the acceptance stack renders
# deterministically — the login of an anonymous visitor, an authenticated
# record list with its navigation chrome, and a registration form. One generic
# resource-neutral assertion carries all of them; the standard audited, the
# reporting and the baseline policy live in `support/accessibility.ts`, not
# here.
#
# Every audit is preceded by the observed state it audits (#1875 review, P1):
# the rows of the list, the dialog of the create form, the credential form of
# the login. axe over a page whose content has not rendered yet is green
# without having seen anything — reduced motion, which the config sets for
# every project, stills animations but does not wait for the answers of the
# backend. The steps which assert those states are the ones of the other
# features, so the audited DOM is the one a reviewer screenshots.
#
# What a green scenario does NOT claim (README "What the audit does not
# cover"): full WCAG or EN 301 549/BITV conformance, keyboard order, focus
# visibility, or anything axe reports as incomplete. best-practice and
# incomplete results are attached to the scenario, never gate it.

@smoke
Feature: WCAG A/AA audit of the representative screen states
  axe answers the audited states of the built SPA with no open violation.

  Scenario: The login of an anonymous visitor answers axe
    # The one state rendered without a session: the anonymous Given drops the
    # inherited login state, so what is audited is the real login form, not a
    # dashboard the SPA redirects to.
    Given the acceptance stack answers
    And I am an anonymous user
    When I open the login screen
    Then the login form is shown
    And the current page has no automatically detectable WCAG A or AA violations

  Scenario Outline: The authenticated <screen> answers axe with its navigation
    # The list states carry the app bar and the menu — the shared navigation
    # chrome of every authenticated screen — with the seeded rows beneath it.
    Given the acceptance stack answers
    When I open the <screen> screen
    Then the list answers with rows
    And no error alert appears
    And the current page has no automatically detectable WCAG A or AA violations

    Examples:
      | screen       |
      | wms list     |
      | keyword list |

  Scenario: The term registration form answers axe
    # The representative create form of the schema-driven inputs; the audit
    # sees the rendered inputs with their labels, before any validation
    # message exists.
    Given the acceptance stack answers
    When I open the create form of keyword
    Then the "create" dialog of keyword is open
    And no error alert appears
    And the current page has no automatically detectable WCAG A or AA violations
