// csw_bench.js — the native k6 load generator of the #1906 CSWFacade benchmark.
//
// One script answers both arms with identical client-visible semantics: the
// direct CSW endpoint (arm=baseline) and the pygeoapi CSWFacade in front of
// it (arm=facade). A scenario is a set of GetRecords/GetRecordById requests
// of one query shape; the acceptance criteria of #1906 name them: q, bbox,
// combined (bbox + keyword + type), datetime, detail (GetRecordById of the
// full stored document) and paging at maxRecords 10/50/100. Every scenario
// runs at the VU level the operator asks for (20 or 100 via VUS) so the two
// arms are compared at the same concurrency.
//
// The workload draws identifiers and keywords from the manifest the seeder
// emitted (scripts/csw_seed_dataset.py --emit-ids), so both arms answer
// from the same seeded corpus and the match rates are a property of the
// dataset, not of chance. The request shapes are the KVP binding of
// backend/csw/views.py: SERVICE/VERSION/REQUEST, typeNames=csw:Record,
// ElementSetName summary|full, resultType=results, Constraint as CQL_TEXT
// over the queryables of csw/queryables.py, 1-based startPosition, and
// GetRecordById by file_identifier.
//
// Telemetry is k6's native OpenTelemetry output — no bespoke tracing:
//
//   k6 run --features=native-tracing \
//     --traces-output=otel=http://localhost:4318 \
//     -e ARM=baseline -e BASE_URL=http://localhost:8000 \
//     -e MANIFEST=manifest.json -e DATASET=representative \
//     -e CACHE=warm -e RUN=r1 -e VUS=20 scripts/csw_bench.js
//
// and MrMap's own spans come from the existing #1779 integration
// (MRMAP_OTEL_ENABLED); the runbook pairs both on the same collector. When
// k6 or the collector is not available the run is disclosed as
// k6-unavailable (the convention of scripts/memory_regression.py), never
// faked: handleSummary then writes nothing and the analyzer reports nulls.
//
// Environment:
//   BASE_URL   target root (default http://localhost:8000)
//   CSW_PATH   endpoint path (default /csw; the facade arm points at the
//              pygeoapi /csw which must answer the same requests)
//   MANIFEST   path of the manifest JSON emitted by the seeder (required)
//   ARM        baseline | facade  (required, never defaulted: it is the label
//   DATASET    seeded tier name     (required  the numbers are filed under,
//   CACHE      warm | cold          (required   and ingest refuses a summary
//   RUN        free-form run label  (required   whose identity differs)
//   VUS        virtual users per scenario   (default 20)
//   DURATION   per-scenario duration        (default 30s)
//   PAGES      comma-separated page sizes   (default 10,50,100)
//   SCENARIOS  comma-separated scenario subset (default all + all pages)
//   SUMMARY_OUT JSONL file handleSummary writes (default csw-bench-summary.jsonl)

import http from 'k6/http';
import { Trend, Counter } from 'k6/metrics';
import { check } from 'k6';
import exec from 'k6/execution';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8000').replace(/\/$/, '');
const CSW_PATH = __ENV.CSW_PATH || '/csw';
// the load knobs may default; the run identity may not. A silently defaulted
// CACHE is a cold run stored as warm, a defaulted ARM files one arm's numbers
// under the other, and no later tool can tell that from a real measurement
function required(name) {
  if (!__ENV[name]) {
    throw new Error(name + ' is required: the identity a summary is stored ' +
                    'under (ARM, DATASET, CACHE, RUN) is never defaulted');
  }
  return __ENV[name];
}
const ARM = required('ARM');
const DATASET = required('DATASET');
const CACHE = required('CACHE');
const RUN = required('RUN');
const VUS = parseInt(__ENV.VUS || '20', 10);
const DURATION = __ENV.DURATION || '30s';
const PAGES = (__ENV.PAGES || '10,50,100').split(',').map((v) => parseInt(v, 10));
const SUMMARY_OUT = __ENV.SUMMARY_OUT || 'csw-bench-summary.jsonl';

// the policy's floor for a run; k6's own defaults (1 VU, 1s) are not a
// benchmark, so a run below the floor is flagged rather than trusted
const MIN_DURATION = (__ENV.MIN_DURATION || '30s').trim();

function durationSeconds(value) {
  const text = String(value == null ? '' : value).trim();
  if (/^\d+(\.\d+)?$/.test(text)) {
    return parseFloat(text);
  }
  const unit = text.match(/^(\d+(?:\.\d+)?)(ms|s|m|h)$/);
  if (!unit) {
    return null;
  }
  const factor = { ms: 0.001, s: 1, m: 60, h: 3600 }[unit[2]];
  return parseFloat(unit[1]) * factor;
}

const MIN_SECONDS = durationSeconds(MIN_DURATION);

if (!__ENV.MANIFEST) {
  throw new Error('MANIFEST is required: seed first and pass the manifest ' +
                  'emitted by scripts/csw_seed_dataset.py --emit-ids');
}
// `open` is k6's init-context global on purpose: importing that name from
// k6/io makes k6 v2.4.0 treat the module as an extension dependency, fail to
// provision and exit 0 without running a single request
const manifest = JSON.parse(open(__ENV.MANIFEST));

// the shared KVP parameters every GetRecords of the benchmark emits; one
// object so both arms provably ask the same shape
const BASE_PARAMS = {
  SERVICE: 'CSW',
  VERSION: '2.0.2',
  REQUEST: 'GetRecords',
  typeNames: 'csw:Record',
  resultType: 'results',
};

const respBytes = new Trend('resp_bytes', true);
const correctnessErrors = new Counter('csw_correctness_errors');

// the enforcement of the floor, after the metrics exist: a run below the
// policy's min_duration is an exploration, not a measurement, and must not
// silently fill the matrix of the decision record with k6's own 1 VU / 1s
// default (finding of review #2294 on #1906)
const RUN_SECONDS = durationSeconds(__ENV.DURATION);
if (MIN_SECONDS !== null && (RUN_SECONDS === null || RUN_SECONDS < MIN_SECONDS)) {
  const missing = String(__ENV.DURATION || 'unset');
  console.error(`workload-missing:duration=${missing}: the run is below `
    + `the policy's min_duration=${MIN_DURATION}, k6's own defaults are `
    + 'not a measurement');
  correctnessErrors.add(1, { scenario: 'workload', reason: 'duration_below_min' });
}

function url(params) {
  const query = Object.keys(params)
    .map((key) => `${encodeURIComponent(key)}=${encodeURIComponent(params[key])}`)
    .join('&');
  return `${BASE_URL}${CSW_PATH}?${query}`;
}

function pick(arr, i) {
  return arr[i % arr.length];
}

// k6 groups its summary by tag set, and only the tags a request is given are
// in it; k6's own scenario tag is not part of the summary groups, so every
// request of a scenario carries the scenario name itself. The custom metrics
// get the same tags, otherwise their numbers would land in the untagged group
// and be attributed to no scenario.
function tagged(scenario, extra) {
  const tags = { scenario: scenario };
  Object.keys(extra || {}).forEach((key) => { tags[key] = extra[key]; });
  return tags;
}

function getRecords(scenario, params, extra) {
  const tags = tagged(scenario, extra);
  const res = http.get(url(params), {
    headers: { Accept: 'application/xml' },
    tags: tags,
  });
  check(res, {
    'status is 200': (r) => r.status === 200,
    'SearchResults answered': (r) =>
      r.body && r.body.indexOf('numberOfRecordsMatched') !== -1,
  });
  const body = res.body || '';
  const matched = body.match(/numberOfRecordsMatched="(\d+)"/);
  const returned = body.match(/numberOfRecordsReturned="(\d+)"/);
  if (res.status === 200 && matched && returned
      && body.indexOf('ExceptionReport') === -1) {
    respBytes.add(body.length, tags);
    const maxRecords = parseInt(params.maxRecords || '10', 10);
    const from = parseInt(params.startPosition || '1', 10) - 1;
    const expected = Math.max(0,
      Math.min(maxRecords, parseInt(matched[1], 10) - from));
    if (parseInt(returned[1], 10) !== expected) {
      // the page the client may see must be exactly the page it asked for;
      // a wrong count on a 200 is a correctness error, not a pass
      correctnessErrors.add(1, tags);
    }
    if (extra && extra.filter && parseInt(matched[1], 10) === 0) {
      // a filter scenario which hits nothing is the broken benchmark of
      // #1906: timing an empty result set proves nothing about the facade,
      // so a zero-hit filter is an error and not a silent pass
      correctnessErrors.add(1, tags);
    }
  } else {
    correctnessErrors.add(1, tags);
  }
  return res;
}

function constraintAnyText(i) {
  const word = i % 2 === 0
    ? manifest.anytext
    : pick(manifest.keywords, i).split(' ')[0];
  return `AnyText = '${word}'`;
}

function constraintSubject(i) {
  return `subject = '${pick(manifest.keywords, i)}'`;
}

function constraintBbox() {
  const b = manifest.bbox.germany;
  return `BBOX(coverage, ${b[0]}, ${b[1]}, ${b[2]}, ${b[3]})`;
}

function constraintCombined(i) {
  return `${constraintBbox()} AND ${constraintSubject(i)} AND type = 'dataset'`;
}

function constraintDatetime(i) {
  const year = 2016 + (i % 10);
  return `date >= '${year}-01-01T00:00:00Z' AND date <= '${year}-12-31T23:59:59Z'`;
}

function getRecordsParams(constraint, elementSet, page, position) {
  const params = Object.assign({}, BASE_PARAMS, {
    ElementSetName: elementSet,
    maxRecords: String(page),
    startPosition: String(position),
  });
  if (constraint) {
    // an empty Constraint parameter is the parameter left to its default
    // (views dropped empty values wholesale, #1154) — so it is not sent
    params.Constraint = constraint;
    params.ConstraintLanguage = 'CQL_TEXT';
  }
  return params;
}

const HANDLERS = {
  q: (i) => getRecords(
    'q', getRecordsParams(constraintAnyText(i), 'summary', 10, 1),
    { filter: 'anytext' }),
  subject: (i) => getRecords(
    'subject', getRecordsParams(constraintSubject(i), 'summary', 10, 1),
    { filter: 'keyword' }),
  bbox: (i) => getRecords(
    'bbox', getRecordsParams(constraintBbox(), 'summary', 10, 1),
    { filter: 'bbox' }),
  combined: (i) => getRecords(
    'combined', getRecordsParams(constraintCombined(i), 'summary', 10, 1),
    { filter: 'bbox+keyword+type' }),
  datetime: (i) => getRecords(
    'datetime', getRecordsParams(constraintDatetime(i), 'summary', 10, 1),
    { filter: 'date' }),
  detail: (i) => {
    const id = pick(manifest.ids, i);
    const tags = tagged('detail', { id: 'seeded' });
    const res = http.get(url({
      SERVICE: 'CSW', VERSION: '2.0.2', REQUEST: 'GetRecordById',
      typeNames: 'csw:Record', ElementSetName: 'full', Id: id,
    }), {
      headers: { Accept: 'application/xml' },
      tags: tags,
    });
    check(res, {
      'status is 200': (r) => r.status === 200,
      'document answered': (r) =>
        r.body && r.body.indexOf('MD_Metadata') !== -1
          && r.body.indexOf('ExceptionReport') === -1,
    });
    if (res.status === 200 && (res.body || '').indexOf('MD_Metadata') !== -1
        && (res.body || '').indexOf('ExceptionReport') === -1) {
      respBytes.add((res.body || '').length, tags);
    } else {
      correctnessErrors.add(1, tags);
    }
    return res;
  },
};

function pagingHandler(page) {
  const scenario = `paging_${page}`;
  return (i) => {
    // a page from the front and a deep page through the merged sources —
    // the deep one is the #1151 query-plan case at every tier
    getRecords(scenario, getRecordsParams('', 'summary', page, 1),
               { page: String(page), depth: 'front' });
    const deepStart = Math.max(1, manifest.count - 3 * page + 1 - (i % page));
    getRecords(scenario, getRecordsParams('', 'summary', page, deepStart),
               { page: String(page), depth: 'deep' });
  };
}

const selected = (__ENV.SCENARIOS
  || Object.keys(HANDLERS).concat(PAGES.map((p) => `paging_${p}`)).join(','))
  .split(',').map((s) => s.trim()).filter(Boolean);

selected.forEach((name) => {
  if (!HANDLERS[name] && !/^paging_\d+$/.test(name)) {
    throw new Error(`unknown scenario '${name}'`);
  }
});

const scenarios = {};
// k6 only puts a tag-defined metric group into the summary when something
// asks for it, and thresholds are the native way to ask: without them the
// per-scenario groups are dropped and the summary holds one untagged total.
// The bounds are far outside any real number on purpose — the gates live in
// the analyzer, and a failing threshold would turn a measurement run into a
// k6 failure.
const thresholds = {};
selected.forEach((name) => {
  thresholds[`http_req_duration{scenario:${name}}`] = ['p(99)<1000000000'];
  thresholds[`http_reqs{scenario:${name}}`] = ['count<1000000000000'];
  thresholds[`http_req_failed{scenario:${name}}`] = ['rate<1000'];
  thresholds[`resp_bytes{scenario:${name}}`] = ['avg<1000000000'];
  thresholds[`csw_correctness_errors{scenario:${name}}`] = ['count<1000000000000'];
});
selected.forEach((name) => {
  scenarios[name] = {
    executor: 'constant-vus',
    vus: VUS,
    duration: DURATION,
    exec: 'runScenario',
  };
});

export const options = {
  scenarios: scenarios,
  thresholds: thresholds,
  // tracing is configured OUTSIDE the script -- --features=native-tracing
  // plus K6_TRACES_OUTPUT; tracesOutput is not a script option and k6 warns
  // about it as an unknown field. The environment variable is read only to
  // disclose on the summary line whether the run had spans enabled at all.
  summaryTrendStats: ['avg', 'min', 'med', 'p(50)', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

export function runScenario() {
  const name = exec.scenario.name;
  // every VU walks the manifest from its own offset, so a run queries the
  // corpus and not its first rows
  const i = (__VU - 1) * 100003 + __ITER;
  if (HANDLERS[name]) {
    HANDLERS[name](i);
  } else {
    pagingHandler(parseInt(name.replace('paging_', ''), 10))(i);
  }
}

// one JSONL line per scenario: the analyzer (scripts/csw_bench.py) owns the
// comparison and the gates, so this emits measurements, never verdicts.
export function handleSummary(data) {
  const perScenario = {};
  const metrics = data.metrics || {};
  Object.keys(metrics).forEach((name) => {
    const match = name.match(/^([^{]+)\{([^}]*)\}$/);
    if (!match) return;
    const [, metric, tagText] = match;
    // only the scenario tag groups the summary; the value is taken after the
    // first colon so a url tag with its own colons cannot confuse the split
    let scenario = null;
    tagText.split(',').forEach((pair) => {
      const at = pair.indexOf(':');
      if (at > 0 && pair.slice(0, at).trim() === 'scenario') {
        scenario = pair.slice(at + 1).trim();
      }
    });
    if (!scenario) return;
    const values = metrics[name].values
      || (metrics[name].data && metrics[name].data.values) || {};
    const entry = perScenario[scenario]
      || (perScenario[scenario] = {
        p50_ms: null, p95_ms: null, p99_ms: null, mean_ms: null,
        requests: 0, error_rate: null, bytes_mean: null,
        correctness_errors: 0,
      });
    if (metric === 'http_req_duration') {
      entry.p50_ms = values['p(50)'] !== undefined ? values['p(50)']
        : (values.med !== undefined ? values.med : null);
      entry.p95_ms = values['p(95)'] !== undefined ? values['p(95)'] : null;
      entry.p99_ms = values['p(99)'] !== undefined ? values['p(99)'] : null;
      entry.mean_ms = values.avg !== undefined ? values.avg : null;
    } else if (metric === 'http_reqs') {
      entry.requests = values.count !== undefined ? values.count : 0;
    } else if (metric === 'resp_bytes') {
      entry.bytes_mean = values.avg !== undefined ? values.avg : null;
    } else if (metric === 'csw_correctness_errors') {
      entry.correctness_errors = values.count !== undefined
        ? values.count : (values.sum !== undefined ? values.sum : 0);
    } else if (metric === 'http_req_failed') {
      entry.error_rate = values.rate !== undefined ? values.rate : null;
    }
  });
  const lines = Object.keys(perScenario).sort().map((scenario) => JSON.stringify(
    Object.assign({
      schema: 'mrmap.csw-bench.v1',
      kind: 'measurement',
      arm: ARM,
      dataset: DATASET,
      cache: CACHE,
      run: RUN,
      scenario: scenario,
      vus: VUS,
      duration: DURATION,
      telemetry: __ENV.K6_TRACES_OUTPUT ? 'otel' : 'unavailable',
      // what deployment answered these requests; the analyzer refuses to
      // compare arms whose fingerprints disagree, so the runbook exports
      // MRMAP_GIT_COMMIT (and friends) around every k6 invocation
      env: [
        ['git_commit', __ENV.MRMAP_GIT_COMMIT],
        ['kernel', __ENV.MRMAP_KERNEL],
        ['project', __ENV.MRMAP_COMPOSE_PROJECT],
      ].filter((pair) => pair[1] !== undefined && pair[1] !== '')
       .reduce((env, pair) => (env[pair[0]] = pair[1], env), {}),
    }, perScenario[scenario])));
  if (!lines.length) {
    // an empty summary is disclosed, not papered over: the analyzer turns a
    // missing file into nulls and a k6-unavailable flag
    return {};
  }
  const out = {};
  out[SUMMARY_OUT] = lines.join('\n') + '\n';
  return out;
}
