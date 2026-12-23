#!/bin/sh
# Runs every test suite of the repository's own tooling in scripts/.
#
# WHY THIS EXISTS
#
# scripts/ holds host-side repository tools: release/migration checks,
# documentation validation and the human decision protocol. The QA container
# binds only ./backend, so these suites run on a plain checkout without agents,
# MCP clients or LLM credentials. The legacy claim suites were removed with
# their tools once the #1391 exception finished (#1794); discovery here is by
# glob, so the summary only ever names what still exists.
#
# WHAT THIS DOES NOT DO
#
# It does not build images or start containers. Suites that want docker probe
# for it and skip the affected checks out loud; the count in the summary is
# then smaller than the count on a docker host, and that is the honest reading
# rather than a green that means nothing. The only network use is the one
# deliberate exception below: provisioning the pinned k6 on a CI runner that
# lacks it, so the k6 live suite cannot report a green it did not measure.
#
# WHAT NEEDS TO BE PRESENT
#
#   git     test_migration_graph_smoke.py drives real repositories. The backend
#           container image (python:*-alpine) has no git, so a job for these
#           suites belongs on a runner with a plain checkout, not inside django.
#   docker  test_dev_image_* use it where they can; absent it, they skip. Under
#           CI it also provisions the pinned k6 (see the exception below).
#   k6      test_k6_workload.py drives live k6 runs against a loopback stub.
#           Locally a missing binary skips those cases out loud; under CI it is
#           a failed check, so this script extracts the binary of the pin from
#           the official grafana/k6 image of the same tag (docker create + cp,
#           never a started container) and puts it on PATH for the suites.
#
# Suites must isolate host-dependent inputs so the same checkout can be tested
# locally and in CI. Report skipped Docker checks rather than implying they ran.
#
# Usage: scripts/check_repo_tooling.sh

set -u

PYTHON=${PYTHON:-python3}
REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$REPO" || exit 1

if [ ! -d scripts ]; then
	echo "check_repo_tooling: no scripts/ directory in $REPO" >&2
	exit 1
fi

# A runner without git would report the migration-graph suite as a failure of
# the code under test, which it is not. Say it once, before the results, so the
# log cannot be read as "the tooling is broken".
if command -v git >/dev/null 2>&1; then
	GIT_NOTE="git found"
else
	GIT_NOTE="no git on this runner: the migration-graph suite will fail for that reason alone"
fi

if command -v docker >/dev/null 2>&1; then
	DOCKER_NOTE="docker found"
else
	DOCKER_NOTE="no docker: image suites skip their container checks"
fi

# The one deliberate network exception, and the reason the k6 suite under CI
# answers rather than vacuously passes (tests/performance/README.md, "Offline
# validation"): the live k6 cases are the point of scripts/test_k6_workload.py,
# and under CI a missing binary of the pin is a failed check, never a silent
# skip. A CI runner without k6 on PATH gets it from the official pinned image
# via docker create + docker cp - the container is never started, no image is
# built, and the pin is read from the suite itself so there is exactly one
# authoritative version. A non-CI run stays as offline as ever: developers
# install k6 per tests/performance/README.md and the suite skips loudly if
# they did not. If provisioning fails the suite still runs and fails for the
# missing binary - an honest red beats a provisioning step that hides one.
K6_NOTE="k6 found"
if ! command -v k6 >/dev/null 2>&1; then
	K6_NOTE="no k6 on PATH"
	if [ -n "${CI:-}" ] && [ -f tests/performance/k6/mrmap_readonly.js ]; then
		if ! command -v docker >/dev/null 2>&1; then
			K6_NOTE="no k6 and no docker to provision it"
		else
			K6_PIN=$(sed -n 's/^PINNED_K6_VERSION = "\([0-9.]*\)".*/\1/p' \
				scripts/test_k6_workload.py | head -n 1)
			if [ -z "$K6_PIN" ]; then
				K6_NOTE="no k6 and no PINNED_K6_VERSION to provision one from"
			else
				K6_TMP=$(mktemp -d)
				trap 'rm -rf "${K6_TMP:-}"' EXIT
				K6_ID=$(docker create "grafana/k6:$K6_PIN" 2>/dev/null)
				K6_PROVISIONED=0
				if [ -n "$K6_ID" ]; then
					for K6_IN_IMAGE in /usr/local/bin/k6 /usr/bin/k6; do
						rm -f "$K6_TMP/k6"
						if docker cp "$K6_ID:$K6_IN_IMAGE" "$K6_TMP/k6" 2>/dev/null \
								&& chmod +x "$K6_TMP/k6" \
								&& "$K6_TMP/k6" version >/dev/null 2>&1; then
							K6_PROVISIONED=1
							break
						fi
					done
					docker rm "$K6_ID" >/dev/null 2>&1
				fi
				if [ "$K6_PROVISIONED" -eq 1 ]; then
					PATH="$K6_TMP:$PATH"
					export PATH
					K6_NOTE="k6 $K6_PIN provisioned from grafana/k6:$K6_PIN"
				else
					rm -rf "$K6_TMP"
					K6_NOTE="no k6 and grafana/k6:$K6_PIN could not provide one"
				fi
			fi
		fi
	fi
fi

echo "Repository tooling suites ($GIT_NOTE, $DOCKER_NOTE, $K6_NOTE)"
echo

FAILED=0
TOTAL=0
for suite in scripts/test_*.py; do
	[ -f "$suite" ] || continue
	TOTAL=$((TOTAL + 1))
	START=$(date +%s)
	OUT=$("$PYTHON" "$suite" 2>&1)
	STATUS=$?
	END=$(date +%s)
	# The suites print their own verdict on the last line; showing it keeps a
	# failure readable without opening a log.
	SUMMARY=$(printf '%s\n' "$OUT" | sed '/^[[:space:]]*$/d' | tail -n 1)
	if [ "$STATUS" -eq 0 ]; then
		printf '  ok    %-38s %4ss  %s\n' "$(basename "$suite")" \
			"$((END - START))" "$SUMMARY"
	else
		FAILED=$((FAILED + 1))
		printf '  FAIL  %-38s %4ss  exit %s\n' "$(basename "$suite")" \
			"$((END - START))" "$STATUS"
		# Every failing check by name, wherever it sits in the output. Printing
		# only the tail was tried and is not enough: a suite with 19 failures
		# and 71 lines of output showed 5 of them, so the log read as a small
		# local problem while the run was actually broken across the board.
		printf '%s\n' "$OUT" | grep -n 'FAIL' | head -n 40 | sed 's/^/        /'
		HIDDEN=$(( $(printf '%s\n' "$OUT" | grep -c 'FAIL') - 40 ))
		[ "$HIDDEN" -gt 0 ] && echo "        ... and $HIDDEN more failing line(s)"
		echo "        last lines:"
		printf '%s\n' "$OUT" | tail -n 12 | sed 's/^/        /'
	fi
done

echo
if [ "$TOTAL" -eq 0 ]; then
	echo "check_repo_tooling: found no suite to run, which is not a pass" >&2
	exit 1
fi
if [ "$FAILED" -ne 0 ]; then
	echo "$FAILED of $TOTAL suite(s) failed." >&2
	exit 1
fi
echo "All $TOTAL suite(s) passed."
