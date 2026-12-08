#!/usr/bin/env python3
"""Offline checks for the OTLP storage smoke harness.

``scripts/otlp_storage_smoke.py`` is the authoritative verification of the
storage half of the observability stack (#1778) and of the provisioned HTTP
latency dashboard (#1781). Its live half needs a Docker Compose stack and
therefore runs in CI or on a developer machine, not in the repository tooling
suite. This spec covers what can be verified without a stack, so the rules
that guard the dashboard and the exported payloads stay executable even
where no stack exists:

* the committed dashboard passes the harness's own dashboard rules, and each
  rule actually fails on the defect it forbids - a foreign metric, a
  look-alike counter family, a bare family reference, ``or vector(0)``, a
  stat which renders no-data as ``0``, a quantile without ``by (le)``, a
  slow formula without the explicit cutoff term, a target on another
  datasource;
* the OTLP payload builder produces the histogram shape the live half
  asserts against - the successful export, the separate failed-status
  export, the restart export - and the decoder rejects non-protobuf input
  and a payload with a second data point;
* the expected-value helpers match the documented arithmetic, so a silent
  change of the fixture numbers cannot quietly move the asserted targets.

Run: ``python3 scripts/test_otlp_storage_smoke.py`` (exit 0 on success).
"""

import importlib.util
import io
import json
import shutil
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TARGET = REPO / "scripts" / "otlp_storage_smoke.py"
SCRATCH = []

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}"
          + (f"  [{detail}]" if detail and not ok else ""))


def load_target():
    spec = importlib.util.spec_from_file_location("otlp_storage_smoke", TARGET)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def committed_dashboard(stores):
    return json.loads((stores.ROOT / stores.DASHBOARD).read_text(encoding="utf-8"))


def panel(doc, title):
    return next(p for p in doc["panels"] if p.get("title") == title)


def failing_checks(stores, document):
    """Run the harness's own dashboard rules against ``document``.

    The rules are not reimplemented here: the harness reads the dashboard
    through :data:`otlp_storage_smoke.DASHBOARD`, so the document is written
    to a ``jsons`` directory of the scratch tree - the layout the file
    provider of the deployment reads - and the path is swapped for the
    duration of the run. The FAIL lines the harness prints name the rules
    which the document violates.
    """
    directory = Path(tempfile.mkdtemp(prefix="otlp-storage-smoke-")) / "jsons"
    SCRATCH.append(directory.parent)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "mrmap_http_latency.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    saved = stores.DASHBOARD
    stores.DASHBOARD = str(path)
    try:
        captured = io.StringIO()
        with redirect_stdout(captured):
            stores.dashboard_checks()
        return [line.strip() for line in captured.getvalue().splitlines()
                if line.strip().startswith("FAIL")]
    finally:
        stores.DASHBOARD = saved


def expect_fail(stores, document, label, needle):
    """The harness must reject ``document``, naming the rule in ``needle``."""
    failures = failing_checks(stores, document)
    check(f"{label} is rejected",
          any(needle in line for line in failures),
          "; ".join(failures) or "the harness accepted it")


def extra_panel(doc, expr):
    """Append a query panel to ``doc`` on the same datasource as the rest."""
    datasource = doc["panels"][0]["targets"][0]["datasource"]
    doc["panels"].append({"title": "Tampered", "type": "stat",
                          "datasource": datasource,
                          "targets": [{"datasource": datasource, "expr": expr}]})


def main():
    if not TARGET.exists():
        print(f"ERROR: target {TARGET} not found")
        return 2
    try:
        stores = load_target()
    except Exception as error:  # noqa: BLE001 - reported, not raised
        print(f"ERROR: could not load {TARGET}: {error}")
        return 2

    # --- the committed dashboard passes the harness's own rules ------------
    try:
        failures = failing_checks(stores, committed_dashboard(stores))
        check("the committed dashboard passes every dashboard rule",
              not failures, "; ".join(failures))
        check("the harness reads the dashboard through the file provider",
              stores.DASHBOARD.endswith("jsons/mrmap_http_latency.json")
              and stores.DASHBOARD_PROVIDER.endswith("mrmap.yml"))
    except Exception as error:  # noqa: BLE001
        check("the committed dashboard passes every dashboard rule",
              False, repr(error))

    family = stores.HTTP_DURATION_METRIC

    # --- every rule fires on the defect it forbids --------------------------
    try:
        foreign = committed_dashboard(stores)
        extra_panel(foreign, 'sum(rate(http_request_method_count{service_instance_id=~".+"}[5m]))')
        expect_fail(stores, foreign, "a foreign metric", "verified histogram family")

        lookalike = committed_dashboard(stores)
        extra_panel(lookalike, f'sum(rate({family}_total{{service_instance_id=~".+"}}[5m]))')
        expect_fail(stores, lookalike, "a look-alike counter family",
                    "verified histogram family")

        bare = committed_dashboard(stores)
        extra_panel(bare, f'sum({family}{{service_instance_id=~".+"}})')
        expect_fail(stores, bare, "a bare family reference", "bare histogram family")

        faked = committed_dashboard(stores)
        extra_panel(faked, f'sum(rate({family}_count[$__rate_interval])) or vector(0)')
        expect_fail(stores, faked, "a fabricated vector(0)", "healthy zero")

        zeroed = committed_dashboard(stores)
        panel(zeroed, "Request rate")["options"]["noValue"] = "0"
        expect_fail(stores, zeroed, "a stat rendering no-data as 0", "healthy zero")

        no_le = committed_dashboard(stores)
        target = panel(no_le, "p95")["targets"][0]
        target["expr"] = target["expr"].replace(" by (le)", "")
        expect_fail(stores, no_le, "a quantile without by (le)", "grouped by le")

        no_cutoff = committed_dashboard(stores)
        panel(no_cutoff, "Slow rate (> 0.4 s)")["targets"][0]["expr"] = (
            f'sum(rate({family}_count[$__rate_interval]))')
        expect_fail(stores, no_cutoff, "a slow formula without the le=0.4 term",
                    "le=0.4 bucket")

        wrong_source = committed_dashboard(stores)
        panel(wrong_source, "Request rate")["targets"][0]["datasource"] = {
            "type": "loki", "uid": "loki"}
        expect_fail(stores, wrong_source, "a target on another datasource",
                    "VictoriaMetrics datasource")
    except Exception as error:  # noqa: BLE001
        check("the dashboard rules fire on their defects", False, repr(error))

    # --- the exported payloads are the contract the live half asserts ------
    try:
        decoded = stores.decoded_metrics(stores.otlp_metrics_payload("writer-a"))
        check("the successful export is the ADR histogram of the writer",
              decoded["name"] == family and decoded["unit"] == "s"
              and decoded["bounds"] == list(stores.HTTP_DURATION_BOUNDARIES)
              and decoded["count"] == stores.OBSERVATIONS_PER_WRITER
              and sum(decoded["buckets"]) == decoded["count"],
              str(decoded))
        check("the successful export carries only the two projected dimensions",
              set(decoded["attributes"]) == {"http.route",
                                             "http.response.status_code"}
              and decoded["attributes"]["http.response.status_code"]
              == stores.OK_STATUS,
              str(decoded["attributes"]))
        check("the cumulative count at the cutoff is the fast observations",
              sum(decoded["buckets"][:decoded["bounds"].index(stores.SLOW_CUTOFF)
                                     + 1]) == stores.FAST_OBSERVATIONS)
        check("the observation beyond every boundary lands in the +Inf bucket",
              decoded["buckets"][-1] == stores.BEYOND_OBSERVATIONS)
        check("the export separates its writers by service.instance.id",
              decoded["resource"].get("service.instance.id") == "writer-a"
              and decoded["resource"].get("service.name") == stores.SERVICE_NAME,
              str(decoded["resource"]))

        failed = stores.decoded_metrics(stores.otlp_metrics_payload(
            "writer-a", status=stores.FAILED_STATUS,
            fast=stores.FAILED_FAST_OBSERVATIONS,
            slow=stores.FAILED_SLOW_OBSERVATIONS, beyond=0))
        check("the failed export is a separate payload of the failed status",
              failed["name"] == decoded["name"]
              and failed["bounds"] == decoded["bounds"]
              and failed["attributes"]["http.response.status_code"]
              == stores.FAILED_STATUS
              and failed["count"] == stores.FAILED_OBSERVATIONS,
              str(failed["attributes"]))

        restart = stores.decoded_metrics(stores.otlp_metrics_payload(
            "writer-a", fast=stores.RESET_OBSERVATIONS, slow=0, beyond=0))
        check("the restart export is the same series with a fresh era",
              restart["attributes"] == decoded["attributes"]
              and restart["count"] == stores.RESET_OBSERVATIONS
              < decoded["count"],
              str(restart["count"]))

        for label, body in (("empty", b""), ("garbage", b"not protobuf at all")):
            try:
                stores.decoded_metrics(body)
                check(f"the decoder rejects {label} input", False, "no exception")
            except (ValueError, IndexError, KeyError):
                check(f"the decoder rejects {label} input", True)

        # a second data point in one payload breaks the one-point contract
        # the exemplar injector of otel_runtime_smoke rebuilds on
        body = stores.otlp_metrics_payload("writer-a")
        resource_metrics = stores.field_values(body, 1)[0]
        scope_metrics = stores.field_values(resource_metrics, 2)[0]
        metric = stores.field_values(scope_metrics, 2)[0]
        histogram = stores.field_values(metric, 9)[0]
        point = stores.field_values(histogram, 1)[0]
        duplicated = stores._bytes(
            1,
            stores._bytes(1, stores.field_values(resource_metrics, 1)[0])
            + stores._bytes(2,
                            stores._bytes(1, stores.field_values(scope_metrics, 1)[0])
                            + stores._bytes(2,
                                            stores._bytes(1, stores.field_values(metric, 1)[0])
                                            + stores._bytes(3, stores.field_values(metric, 3)[0])
                                            + stores._bytes(9,
                                                            stores._bytes(1, point)
                                                            + stores._bytes(1, point)
                                                            + stores._int(2, 2)))))
        try:
            stores.decoded_metrics(duplicated)
            check("the decoder rejects a second data point", False, "no exception")
        except (ValueError, IndexError, KeyError):
            check("the decoder rejects a second data point", True)
    except Exception as error:  # noqa: BLE001
        check("the payload contract holds", False, repr(error))

    # --- the arithmetic the live half asserts against ----------------------
    try:
        check("the fleet expectation is eight strictly slow observations",
              stores.expected_strictly_slow() == 8.0,
              str(stores.expected_strictly_slow()))
        check("after a writer restart the expectation is five",
              stores.expected_strictly_slow(reset=True) == 5.0,
              str(stores.expected_strictly_slow(reset=True)))
        check("the fleet expectation is four failed observations",
              stores.expected_failed_total() == 4.0,
              str(stores.expected_failed_total()))
        check("the cutoff is the explicit 0.4 s boundary of the view",
              str(stores.SLOW_CUTOFF) == "0.4"
              and stores.SLOW_CUTOFF in stores.HTTP_DURATION_BOUNDARIES)
    except Exception as error:  # noqa: BLE001
        check("the expected-value arithmetic holds", False, repr(error))

    # --- the reader of aggregated instant queries --------------------------
    try:
        check("scalar_value reads the one number of a scalar result",
              stores.scalar_value([{"value": [0, "42.5"]}]) == 42.5)
        for label, result in (("no series", []),
                              ("two series", [{"value": [0, "1"]}, {"value": [0, "2"]}]),
                              ("an unreadable value", [{"value": [0, "x"]}]),
                              ("a missing value", [{}])):
            check(f"scalar_value answers None for {label}",
                  stores.scalar_value(result) is None, str(result))
    except Exception as error:  # noqa: BLE001
        check("the scalar reader behaves", False, repr(error))

    failed = [name for name, ok, _ in RESULTS if not ok]
    for path in SCRATCH:
        shutil.rmtree(path, ignore_errors=True)
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    for name in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
