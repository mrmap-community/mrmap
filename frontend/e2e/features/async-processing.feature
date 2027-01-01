# Background work as an observable business outcome (#1693). The scenario
# queues real work through the API and then waits — bounded, without a single
# sleep in the layer below — for the process which reports it to settle in the
# only authority the harness reads: the API. No uuid, no timeout and no queue
# name appears below; the record is named, the vocabulary of states belongs to
# `notify/enums.py` and the waiting belongs to the step layer (#1687).
#
# The deterministic scenario runs on the documented stack: the job and its
# process are created by the POST itself, so their existence and their queued
# report are observable without a worker taking the work. Scenarios tagged
# @worker additionally require the stack's `celery-worker` to run the job and
# are executed by `npm run bdd:worker` only (README "Waiting for background
# work") — the default tiers exclude them so they can never pass silently on a
# stack which runs no worker.

Feature: Queued background work reports itself through the API
  A job queued through the API is answered with its record and followed by the
  background process which reports it.

  Scenario: The queued update job reports itself in the background activity
    Given the acceptance stack answers
    And I am authenticated as admin through the API
    When I queue the update job for the record named "{seed.wms.title}"
    Then a POST request matching "/api/registry/update/webmapservice-update-jobs" is answered with 201
    And the update background process reaches queued
    And every API call of the scenario is answered below 400

  @worker
  Scenario: A worker completes the queued update job
    # Requires the stack of the README with its `celery-worker` running; the
    # waiter fails fast when the process terminates as failed or aborted and
    # reports its last observed state when the bounded deadline runs out.
    Given the acceptance stack answers
    And I am authenticated as admin through the API
    When I queue the update job for the record named "{seed.wms.title}"
    Then the update background process reaches completed
