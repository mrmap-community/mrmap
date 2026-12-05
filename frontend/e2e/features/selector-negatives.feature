# The negative probes of #1690: the same tier as the #1689 canary, and excluded
# from every green run in exactly the same way (`@intentional-failure` is grepped
# out of `npm test` and `npm run bdd:smoke`; `npm run bdd:demonstrate` opts into
# the tier by name and must exit nonzero).
#
# They are red on a healthy stack — that is their whole point. Each asserts the
# absence of a control the seeded SPA does render, so a screen which stops
# rendering it cannot pass. A harness which could only prove presence would let a
# missing button through, which is the accident #1690 exists to prevent.
#
# Every scenario of this file needs the seeded stack, like the other features.

@intentional-failure @negative
Feature: An absent control cannot pass
  Four probes which must fail while the screens are healthy.

  Scenario Outline: The <resource> record of the seed really does offer <action>
    # The first assertion is the positive one of `resource-screens.feature`, the
    # same step and the same adapter method as the probe below it: it has to
    # locate the control, which is what makes the deliberate failure land on the
    # absence assertion rather than on a screen which never rendered the row.
    # `bddgen` fails the run on an undefined step, so "unknown step" cannot be
    # the reason either (#1690 review, finding 4).
    Given the acceptance stack answers
    When I open the list of <resource>
    Then the record "<record>" of <resource> offers the "<action>" action
    And the "<action>" action of the record "<record>" of <resource> is missing

    Examples:
      | resource | record                   | action |
      | wms      | {seed.wms.title}         | show   |
      | dataset  | {seed.dataset.title}     | select |
      | keyword  | {seed.keyword}           | edit   |

  Scenario: No dialog of the WMS list is open while it is being listed
    # The positive counterpart is the edit-dialog scenario of
    # resource-screens.feature. Here the same assertion must be red, because the
    # list opens no dialog on its own: a step which only asked "is any dialog
    # open" — or which counted dialogs — would pass on the confirmation of an
    # unrelated action.
    Given the acceptance stack answers
    When I open the list of wms
    Then the "create" dialog of wms is open
