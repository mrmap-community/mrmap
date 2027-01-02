import type OpenAPIClientAxios from 'openapi-client-axios';

import { AdminContext, Create, Edit, HttpError, SimpleForm, TextInput } from 'react-admin';

import { fireEvent, render, screen } from '@testing-library/react';
import { AxiosError, AxiosHeaders } from 'axios';
import { describe, expect, it, vi } from 'vitest';

import GlobalFormError from '../jsonapi/components/GlobalFormError';
import dataProvider from './dataProvider';

vi.mock('./i18nProvider', () => ({ default: { getLocale: () => 'en' } }));
vi.mock('../jsonapi/utils', () => ({
  capsulateJsonApiPrimaryData: (data: unknown) => data,
  encapsulateJsonApiDocumentData: vi.fn(),
  encapsulateJsonApiPrimaryData: (_: unknown, data: unknown) => data,
}));

const globalMessage = 'There is an existing harvesting job for this service.';
type ApiError = { detail: string; source?: { pointer?: string }; status?: string; code?: string };

const makeProvider = (errors: ApiError[], status = 400) => {
  const error = new AxiosError(`Request failed with status code ${status}`, 'ERR_BAD_REQUEST', undefined, undefined, {
    data: { errors }, status, statusText: '', headers: {},
    config: { headers: new AxiosHeaders() },
  });
  const request = vi.fn().mockRejectedValue(error);
  const getAxiosConfigForOperation = vi.fn(() => ({}));
  const httpClient = {
    getOperation: vi.fn(() => ({})),
    getAxiosConfigForOperation,
    axiosConfigDefaults: {},
    client: { request, api: { getAxiosConfigForOperation } },
  } as unknown as OpenAPIClientAxios;
  return dataProvider({ httpClient });
};

describe('JSON:API validation errors', () => {
  it.each(['create', 'update'] as const)('maps global and field errors for %s', async (method) => {
    const provider = makeProvider([
      { detail: globalMessage, status: '400', code: 'unique', source: { pointer: '/data' } },
      { detail: 'Invalid title', source: { pointer: '/data/attributes/title' } },
      { detail: 'Invalid service', source: { pointer: '/data/relationships/service' } },
      { detail: 'Invalid ID', source: { pointer: '/data/id' } },
    ]);
    const params = { id: 1, data: { title: 'New title' }, previousData: { id: 1 } };
    const submission = method === 'create'
      ? provider.create('HarvestingJob', params)
      : provider.update('HarvestingJob', params);
    await expect(submission).rejects.toMatchObject({
      status: 400,
      body: { errors: {
        root: { serverError: globalMessage },
        title: 'Invalid title', service: 'Invalid service', id: 'Invalid ID',
      } },
    });
  });

  it.each([undefined, {}, { pointer: '' }])('handles errors without a field pointer (%j)', async (source) => {
    const provider = makeProvider([{ detail: globalMessage, source }]);
    await expect(provider.create('HarvestingJob', { data: {} })).rejects.toMatchObject({
      body: { errors: { root: { serverError: globalMessage } } },
    });
  });

  // the record editor's findings rail needs the untouched error members:
  // the rule id, severity and ISO family survive beside the mapped messages
  it('hands the raw json:api error members through on the body', async () => {
    const findingError = {
      detail: 'CI-0160: extent missing', status: '400', code: 'invalid',
      source: { pointer: '/data/attributes/extent' },
      rule: 'CI-0160', severity: 'warning', meta: { family: 'extents' },
    };
    const provider = makeProvider([findingError]);
    await expect(provider.update('DatasetMetadataRecord', { id: 1, data: {}, previousData: { id: 1 } }))
      .rejects.toMatchObject({
        body: { jsonApiErrors: [findingError] },
      });
  });

  it('retains multiple global error messages', async () => {
    const provider = makeProvider([
      { detail: globalMessage, source: { pointer: '/data' } },
      { detail: 'Another validation error', source: { pointer: '/data' } },
    ]);
    await expect(provider.create('HarvestingJob', { data: {} })).rejects.toMatchObject({
      body: { errors: { root: { serverError: `${globalMessage}\nAnother validation error` } } },
    });
  });

  it('throws an HttpError for a bad request', async () => {
    const provider = makeProvider([]);
    await expect(provider.create('HarvestingJob', { data: {} })).rejects.toBeInstanceOf(HttpError);
  });

  it.each(['create', 'update'] as const)('displays the global error in a %s form', async (method) => {
    const provider = makeProvider([{ detail: globalMessage, source: { pointer: '/data' } }]);
    const record = { id: 1, title: 'Harvesting job' };
    provider.getOne = vi.fn().mockResolvedValue({ data: record });
    const form = <SimpleForm defaultValues={{ title: record.title }}><GlobalFormError /><TextInput source="title" /></SimpleForm>;
    render(
      <AdminContext dataProvider={provider}>
        {method === 'create'
          ? <Create resource="HarvestingJob" redirect={false}>{form}</Create>
          : <Edit resource="HarvestingJob" id={1} mutationMode="pessimistic" redirect={false}>{form}</Edit>}
      </AdminContext>
    );
    const title = await screen.findByRole('textbox');
    fireEvent.change(title, { target: { value: 'Changed title' } });
    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    expect(await screen.findByText(globalMessage)).toBeVisible();
    expect(screen.getByRole('textbox')).toHaveValue('Changed title');
  });
});

/**
 * The nested create of the #737 administration screens: adding a member and
 * assigning a role post into a related collection (`POST
 * /organizations/{id}/members`, `POST /roles/{id}/memberships`), so the
 * parent must reach the operation as its path parameter - the plain
 * `create_User` route would create a user instead of adding one.
 */
describe('create into a related collection', () => {
  const makeCreateProvider = () => {
    const request = vi.fn().mockResolvedValue({ data: { data: { id: 'u9' } } });
    const getAxiosConfigForOperation =
      vi.fn<(operationId: string, args: unknown[]) => unknown>(() => ({}));
    const getOperation = vi.fn(() => ({}));
    const httpClient = {
      getOperation,
      getAxiosConfigForOperation,
      axiosConfigDefaults: {},
      client: { request, api: { getAxiosConfigForOperation } },
    } as unknown as OpenAPIClientAxios;
    return { provider: dataProvider({ httpClient }), request, getAxiosConfigForOperation, getOperation };
  };

  it('posts to the related collection named by the meta parent', async () => {
    const { provider, getAxiosConfigForOperation } = makeCreateProvider();

    await provider.create('User', {
      data: { id: 'u9' },
      meta: { relatedResource: { resource: 'Organization', id: 'o1' } },
    });

    const [operationId, args] = getAxiosConfigForOperation.mock.calls[0];
    expect(operationId).toBe('create_related_User_of_Organization');
    expect(args[0]).toEqual({ OrganizationId: 'o1' });
    // the body is the user's resource identifier; the mocked capsulate is the identity
    expect(args[1]).toEqual({ data: { id: 'u9' } });
  });

  it('names the role parent of a membership assign with its own path parameter', async () => {
    const { provider, getAxiosConfigForOperation } = makeCreateProvider();

    await provider.create('RoleMembership', {
      data: { role: { id: 'r2' }, user: { id: 'u9' } },
      meta: { relatedResource: { resource: 'Role', id: 'r2' } },
    });

    const [operationId, args] = getAxiosConfigForOperation.mock.calls[0];
    expect(operationId).toBe('create_related_RoleMembership_of_Role');
    expect(args[0]).toEqual({ RoleId: 'r2' });
  });

  it('keeps a create without meta on the plain operation', async () => {
    const { provider, getAxiosConfigForOperation } = makeCreateProvider();

    await provider.create('User', { data: { username: 'ada' } });

    const [operationId, args] = getAxiosConfigForOperation.mock.calls[0];
    expect(operationId).toBe('create_User');
    expect(args[0]).toBeUndefined();
  });

  it('refuses to write without its parent instead of posting a malformed path', async () => {
    const { provider, request, getOperation } = makeCreateProvider();

    // the screens can hold an unresolved selection at runtime - the scope of
    // #737 answers `undefined` until the caller's organizations arrived; the
    // type names an id, so the runtime case has to be simulated here
    await expect(provider.create('User', {
      data: { id: 'u9' },
      meta: { relatedResource: { resource: 'Organization', id: undefined } as never },
    })).rejects.toThrow(/unresolved 'Organization' parent/);

    expect(request).not.toHaveBeenCalled();
    expect(getOperation).not.toHaveBeenCalled();
  });
});

/**
 * The failures which carry no answer at all: the catch of `create` read
 * `error.response.status` on every error, so a backend which never answered -
 * an unreachable host, a timeout - surfaced as a TypeError instead of the
 * error the screen can name. `update` and `custom` already guard with
 * `axios.isAxiosError`; `create` does the same now (#1463).
 */
describe('a request which never got an answer', () => {
  const makeRejectingProvider = (error: unknown) => {
    const request = vi.fn().mockRejectedValue(error);
    const getAxiosConfigForOperation = vi.fn(() => ({}));
    const httpClient = {
      getOperation: vi.fn(() => ({})),
      getAxiosConfigForOperation,
      axiosConfigDefaults: {},
      client: { request, api: { getAxiosConfigForOperation } },
    } as unknown as OpenAPIClientAxios;
    return { provider: dataProvider({ httpClient }), request };
  };

  it.each(['create', 'update'] as const)('lets the error of %s through unharmed', async (method) => {
    const networkError = new Error('Network Error');
    const { provider } = makeRejectingProvider(networkError);

    const submission = method === 'create'
      ? provider.create('HarvestingJob', { data: { title: 'Harvesting run' } })
      : provider.update('HarvestingJob', { id: 1, data: { title: 'Harvesting run' }, previousData: { id: 1 } });

    await expect(submission).rejects.toBe(networkError);
  });

  it('does not mistake an axios error without a response for a bad request', async () => {
    const timeout = new AxiosError('timeout of 5000ms exceeded', 'ECONNABORTED');
    const { provider } = makeRejectingProvider(timeout);

    await expect(provider.create('HarvestingJob', { data: {} })).rejects.toBe(timeout);
  });
});

/** The provider of a create whose request was answered with `status`. */
const makeAnsweringProvider = (status: number, data: unknown) => {
  const request = vi.fn().mockResolvedValue({ status, data });
  const getAxiosConfigForOperation = vi.fn(() => ({}));
  const httpClient = {
    getOperation: vi.fn(() => ({})),
    getAxiosConfigForOperation,
    axiosConfigDefaults: {},
    client: { request, api: { getAxiosConfigForOperation } },
  } as unknown as OpenAPIClientAxios;
  return { provider: dataProvider({ httpClient }), request };
};

/**
 * The create of the three service resources is answered `202 Accepted` with the
 * `BackgroundProcess` which was asked to do the work (`AsyncCreateMixin` of
 * `backend/extras/viewsets.py`): the service row comes into the world in the
 * task, so the answer of the POST carries no id of the new record at all - only
 * the id of the process. The provider must not turn that answer into a record
 * of the service resource: react-admin merges whatever a create answers into
 * the `getOne` cache of the resource, and a cached service which the worker has
 * not created yet is a lie the whole UI then believes (#1910).
 */
describe('create accepted for background processing', () => {
  const acceptance = {
    data: {
      type: 'BackgroundProcess',
      id: '79907',
      attributes: { stringRepresentation: 'registering None' },
    },
  };

  it('refuses to answer a 202 as a created record', async () => {
    const { provider } = makeAnsweringProvider(202, acceptance);

    // no fabricated id, no record of the resource - the standard create has no
    // honest answer for an acceptance and says so instead of caching one
    await expect(
      provider.create('WebMapService', { data: { title: 'x', getCapabilitiesUrl: 'https://example.org/wms' } }),
    ).rejects.toBeInstanceOf(HttpError);
  });

  it('answers the accepted registration with the real process and nothing invented', async () => {
    const { provider } = makeAnsweringProvider(202, acceptance);

    const { data, accepted } = await provider.createAccepted('WebMapService', {
      data: { title: 'x', getCapabilitiesUrl: 'https://example.org/wms' },
    });

    // the process keeps its own identity; the submitted service is not echoed
    // back as if it existed
    expect(accepted).toBe(true);
    expect(data.id).toBe('79907');
    expect(data).not.toHaveProperty('title');
    expect(data).not.toHaveProperty('getCapabilitiesUrl');
  });

  it('refuses an acceptance which names no process instead of inventing an id', async () => {
    // the case the issue measured: an answer whose primary data carries the
    // process and nothing of a record - no id at all
    const { provider } = makeAnsweringProvider(202, {
      data: { type: 'BackgroundProcess', attributes: { status: 'queued' } },
    });

    await expect(
      provider.createAccepted('WebMapService', { data: { title: 'x' } }),
    ).rejects.toMatchObject({ status: 202 });
  });

  it('refuses a 202 whose primary data is not a background process', async () => {
    const { provider } = makeAnsweringProvider(202, {
      data: { type: 'WebMapService', id: '12', attributes: { title: 'x' } },
    });

    await expect(
      provider.createAccepted('WebMapService', { data: { title: 'x' } }),
    ).rejects.toMatchObject({ status: 202 });
  });

  it('leaves an accepted create which answered a record of its own alone', async () => {
    const { provider } = makeAnsweringProvider(201, {
      data: { type: 'User', id: 'u9', attributes: { username: 'ada' } },
    });

    const { data, accepted } = await provider.createAccepted('User', { data: { username: 'ada' } });

    expect(accepted).toBe(false);
    // the mocked encapsulate is the identity, so this is the document's own data
    expect(data).toEqual({ type: 'User', id: 'u9', attributes: { username: 'ada' } });
  });
});

/**
 * The reason of a refused write has to reach the user: the CSRF rejection of
 * #1910 answered 403 with the reason in its body and the UI repeated nothing but
 * a status line, because only an answered 400 was ever read.
 */
describe('a refused create names the server answer', () => {
  const csrfFailure = {
    errors: [{
      detail: 'CSRF Failed: Origin checking failed - http://127.0.0.1:18081 does not match any trusted origins.',
      status: '403',
      code: 'permission_denied',
    }],
  };

  it('notifies what the server said, with the status the server answered', async () => {
    const provider = makeProvider(csrfFailure.errors, 403);

    await expect(provider.create('WebMapService', { data: { title: 'x' } }))
      .rejects.toMatchObject({
        message: csrfFailure.errors[0].detail,
        status: 403,
        body: { errors: { root: { serverError: csrfFailure.errors[0].detail } } },
      });
  });

  it('keeps the answered document reachable for the auth contract of #834', async () => {
    const provider = makeProvider(csrfFailure.errors, 403);

    // authProvider.checkError reads the json:api code off the response body to
    // tell a dead credential from a refused action; a mapped error which lost
    // the document would log a live session out or keep a dead one
    await expect(provider.create('WebMapService', { data: { title: 'x' } }))
      .rejects.toMatchObject({ response: { data: csrfFailure } });
  });

  it('maps the same refusal of an accepted registration', async () => {
    const provider = makeProvider(csrfFailure.errors, 403);

    await expect(provider.createAccepted('WebMapService', { data: { title: 'x' } }))
      .rejects.toMatchObject({
        message: csrfFailure.errors[0].detail,
        status: 403,
        response: { data: csrfFailure },
      });
  });

  it('keeps the authentication code of a dead credential readable', async () => {
    const deadSession = {
      errors: [{ detail: 'Session not found.', status: '403', code: 'not_authenticated' }],
    };
    const provider = makeProvider(deadSession.errors, 403);

    // authProvider.checkError logs out on this code alone - the status is the
    // same as a refused action, so losing the code keeps a dead session alive
    await expect(provider.create('WebMapService', { data: { title: 'x' } }))
      .rejects.toMatchObject({
        status: 403,
        response: { data: { errors: [{ code: 'not_authenticated' }] } },
      });
  });

  /**
   * An `errors` array is the contract of the api, but the answer of a refused
   * write may come from a proxy in front of it: an entry which is no object, or
   * a `source.pointer` which is no text, used to replace the readable refusal
   * by a TypeError of the mapping itself - and the user of #1910 saw nothing
   * but a status line for an answer which named the reason.
   */
  const malformedEntries: [string, unknown[], string][] = [
    ['an entry which is no object at all', [null, { detail: 'Only the proxy spoke.' }], 'Only the proxy spoke.'],
    ['an entry which is a bare string', ['upstream failed', { detail: 'Only the proxy spoke.' }], 'Only the proxy spoke.'],
    ['a pointer which is no text', [{ detail: 'Only the proxy spoke.', source: { pointer: 42 } }], 'Only the proxy spoke.'],
    ['a source which is no object', [{ detail: 'Only the proxy spoke.', source: 'title' }], 'Only the proxy spoke.'],
  ];
  it.each(malformedEntries)(
    'names the reason of a refusal whose errors carry %s',
    async (_name, errors, message) => {
      const provider = makeProvider(errors as never, 403);

      await expect(provider.create('WebMapService', { data: { title: 'x' } }))
        .rejects.toMatchObject({
          message,
          status: 403,
          body: { errors: { root: { serverError: message } } },
        });
    },
  );

  it('keeps the status of an entry which answers neither detail nor pointer', async () => {
    const provider = makeProvider([{ source: { pointer: '/data/attributes/title' } }] as never, 422);

    // nothing to say about a field which no error names: the answer of the
    // server stays the message, and the form shows no invented field error
    const error = await provider.create('WebMapService', { data: { title: 'x' } })
      .catch((caught: unknown) => caught);
    expect(error).toMatchObject({ status: 422, message: 'Request failed with status code 422' });
    expect((error as { body: { errors: unknown } }).body.errors).toEqual({});
    expect(error).toMatchObject({ response: { data: { errors: [{ source: { pointer: '/data/attributes/title' } }] } } });
  });

  it.each([
    ['an html gateway page', '<html><body>502 Bad Gateway</body></html>'],
    ['errors which are no array', { errors: 'upstream failed' }],
    ['a body without errors', { detail: 'upstream failed' }],
  ])('keeps %s on the plain error path with its own status', async (_name, data) => {
    const error = new AxiosError('Request failed with status code 502', 'ERR_BAD_RESPONSE', undefined, undefined, {
      data, status: 502, statusText: '', headers: {}, config: { headers: new AxiosHeaders() },
    });
    const request = vi.fn().mockRejectedValue(error);
    const getAxiosConfigForOperation = vi.fn(() => ({}));
    const httpClient = {
      getOperation: vi.fn(() => ({})),
      getAxiosConfigForOperation,
      axiosConfigDefaults: {},
      client: { request, api: { getAxiosConfigForOperation } },
    } as unknown as OpenAPIClientAxios;
    const provider = dataProvider({ httpClient });

    // a body which only looks like a json:api error document must not be
    // iterated as one; the status the server answered survives, because
    // authProvider.checkError decides the session on it - and with it the
    // answered document, which is where that check reads the json:api code
    await expect(provider.create('WebMapService', { data: { title: 'x' } }))
      .rejects.toMatchObject({ status: 502, response: { data } });
  });
});

describe('parent service counts', () => {
  it('uses the element filters and returns the distinct-service count', async () => {
    const request = vi.fn().mockResolvedValue({ data: { count: 3 } });
    const getAxiosConfigForOperation = vi.fn(() => ({}));
    const operationId = 'count_parent_services_FeatureType';
    const httpClient = {
      getOperation: vi.fn(() => ({})),
      getAxiosConfigForOperation,
      axiosConfigDefaults: {},
      client: { request, api: { getAxiosConfigForOperation } },
    } as unknown as OpenAPIClientAxios;
    const provider = dataProvider({ httpClient });

    await expect(
      provider.countParentServices('FeatureType', {
        search: 'water',
        is_active: false,
        optional_filter: null,
      }),
    ).resolves.toBe(3);

    expect(getAxiosConfigForOperation).toHaveBeenCalledWith(operationId, [
      [
        { name: 'filter[search]', value: 'water' },
        { name: 'filter[is_active]', value: false },
        { name: 'filter[optional_filter]', value: 'null' },
      ],
      undefined,
      {},
    ]);
    expect(request).toHaveBeenCalledOnce();
  });

  it('rejects a malformed count instead of showing it as a valid number', async () => {
    const request = vi.fn().mockResolvedValue({ data: { count: '3' } });
    const getAxiosConfigForOperation = vi.fn(() => ({}));
    const httpClient = {
      getOperation: vi.fn(() => ({})),
      getAxiosConfigForOperation,
      axiosConfigDefaults: {},
      client: { request, api: { getAxiosConfigForOperation } },
    } as unknown as OpenAPIClientAxios;

    await expect(
      dataProvider({ httpClient }).countParentServices('Layer', {}),
    ).rejects.toThrow("Invalid parent service count returned for 'Layer'.");
  });
});

/**
 * A resource the schema gives no `retrieve_` operation for has no record to
 * answer; the call used to swallow that and return `{ data: [] }` - an array
 * where a record belongs - so the screen showed an empty record instead of
 * failing (#1463, the family of #948 and #1034).
 */
describe('getOne of a resource without a retrieve operation', () => {
  const makeProvider = (getAxiosConfigForOperation: ReturnType<typeof vi.fn>) => {
    const request = vi.fn().mockResolvedValue({ data: { data: { id: '7', type: 'HarvestingJob' } } });
    const httpClient = {
      getOperation: vi.fn(() => undefined),
      getAxiosConfigForOperation,
      axiosConfigDefaults: {},
      client: { request, api: { getAxiosConfigForOperation } },
    } as unknown as OpenAPIClientAxios;
    return { provider: dataProvider({ httpClient }), request };
  };

  it('answers HttpError 404 instead of an array in place of the record', async () => {
    const throwing = vi.fn(() => {
      throw new Error('Operation not found.');
    });
    const { provider, request } = makeProvider(throwing);

    const retrieval = provider.getOne('HarvestingJob', { id: '7' });
    await expect(retrieval).rejects.toBeInstanceOf(HttpError);
    await expect(retrieval).rejects.toMatchObject({ status: 404 });
    await expect(retrieval).rejects.toThrow(/retrieve_HarvestingJob/);
    expect(request).not.toHaveBeenCalled();
  });

  it('still reads the record while the operation does exist', async () => {
    const { provider } = makeProvider(vi.fn(() => ({})));

    await expect(provider.getOne('HarvestingJob', { id: '7' }))
      .resolves.toMatchObject({ data: { id: '7' } });
  });
});

describe('realtime subscriptions', () => {
  // the transport contract of issue #1209: the backend only delivers to the
  // connections which subscribed to a topic (notify/consumers.py), so the
  // provider has to mirror its local subscriptions onto the socket - and
  // re-announce them over every new socket, because a reconnect happens on a
  // fresh connection which knows none of them (RealtimeBus re-attaches).
  const provider = makeProvider([]);

  type FakeSocket = {
    readyState: number;
    send: ReturnType<typeof vi.fn>;
    onmessage: ((event: MessageEvent) => void) | null;
  };
  const socketIn = (readyState: number): FakeSocket => ({
    readyState,
    send: vi.fn(),
    onmessage: null,
  });

  const framesSent = (socket: FakeSocket) =>
    socket.send.mock.calls.map(([frame]) => JSON.parse(String(frame)));
  const subscribedTopics = (socket: FakeSocket) =>
    framesSent(socket)
      .filter(frame => frame.action === 'subscribe')
      .map(frame => frame.topic);

  const attach = (socket: FakeSocket) =>
    provider.attachRealtimeOnMessage(socket as unknown as WebSocket);

  it('announces a topic subscribed while the socket connects when it opens', async () => {
    const connecting = socketIn(WebSocket.CONNECTING);
    await attach(connecting);
    const observer = vi.fn();
    const topic = 'resource/BackgroundProcess/11111111-1111-4111-8111-111111111111';

    await provider.subscribe(topic, observer);
    expect(connecting.send).not.toHaveBeenCalled();

    const opened = socketIn(WebSocket.OPEN);
    await attach(opened);
    expect(framesSent(opened)).toEqual([{ action: 'subscribe', topic }]);

    await provider.unsubscribe(topic, observer);
  });

  it('joins a topic once for all its observers and leaves it with the last', async () => {
    const socket = socketIn(WebSocket.OPEN);
    await attach(socket);
    const first = vi.fn();
    const second = vi.fn();
    const topic = 'resource/HarvestingJob';

    await provider.subscribe(topic, first);
    await provider.subscribe(topic, second);
    expect(subscribedTopics(socket)).toEqual([topic]);

    await provider.unsubscribe(topic, first);
    expect(framesSent(socket)).toEqual([{ action: 'subscribe', topic }]);

    await provider.unsubscribe(topic, second);
    expect(framesSent(socket)).toEqual([
      { action: 'subscribe', topic },
      { action: 'unsubscribe', topic },
    ]);
  });

  it('dispatches a bus message only to the observers of its topic', async () => {
    const socket = socketIn(WebSocket.OPEN);
    await attach(socket);
    const watcher = vi.fn();
    const bystander = vi.fn();
    const record = { type: 'BackgroundProcess', id: '7', attributes: { phase: 'running' } };

    await provider.subscribe('resource/BackgroundProcess/7', watcher);
    await provider.subscribe('resource/BackgroundProcess/8', bystander);

    socket.onmessage?.({
      data: JSON.stringify({
        topic: 'resource/BackgroundProcess/7',
        event: { type: 'updated', payload: { ids: ['7'], records: [record] } },
      }),
    } as MessageEvent);

    expect(watcher).toHaveBeenCalledWith({
      type: 'updated',
      payload: { ids: ['7'], records: [record] },
    });
    expect(bystander).not.toHaveBeenCalled();

    await provider.unsubscribe('resource/BackgroundProcess/7', watcher);
    await provider.unsubscribe('resource/BackgroundProcess/8', bystander);
  });

  it('replays every live subscription to each new socket', async () => {
    const keep = vi.fn();
    const alsoKeep = vi.fn();
    const first = socketIn(WebSocket.OPEN);
    await attach(first);
    await provider.subscribe('resource/BackgroundProcess/keep', keep);
    await provider.subscribe('resource/BackgroundProcess/alsoKeep', alsoKeep);

    // the socket of RealtimeBus dies; the hook re-attaches a new one, whose
    // send is a fresh mock - everything observed must be announced again or
    // the reloaded screen goes silent until its next refetch
    const second = socketIn(WebSocket.OPEN);
    await attach(second);
    expect(subscribedTopics(second)).toEqual([
      'resource/BackgroundProcess/keep',
      'resource/BackgroundProcess/alsoKeep',
    ]);

    await provider.unsubscribe('resource/BackgroundProcess/keep', keep);
    await provider.unsubscribe('resource/BackgroundProcess/alsoKeep', alsoKeep);
  });
});
