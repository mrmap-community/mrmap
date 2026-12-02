import type { HttpError as RaHttpError, RaRecord } from 'react-admin';
import { AdminContext, TextInput } from 'react-admin';
import { useLocation } from 'react-router-dom';

import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import CreateGuesser from './CreateGuesser';

const state = vi.hoisted(() => ({
  /** the create operation of the resource under test, as the schema answers it */
  operation: undefined as { responses?: Record<string, unknown> } | undefined,
  create: vi.fn(),
  createAccepted: vi.fn(),
  setOpen: vi.fn(),
}));

vi.mock('../hooks/useOperation', () => ({
  default: () => state.operation,
}));
vi.mock('./SchemaFormFields', () => ({
  default: () => <TextInput source="title" />,
}));
vi.mock('../../components/Resource/BackgroundProcess/JobCenter/BackgroundJobCenterContext', () => ({
  useBackgroundJobCenter: () => ({ setOpen: state.setOpen }),
}));

/** Where the router ended up after the submission - the redirect of the screen
 *  is what tells an accepted registration apart from a created record. */
const LocationProbe = () => {
  const location = useLocation();
  return <span data-testid="location">{location.pathname}</span>;
};

/** the query cache of the rendered admin, so a spec can ask what it holds */
let queryClient: QueryClient;
const QueryClientProbe = () => {
  queryClient = useQueryClient();
  return null;
};

const makeProvider = () =>
  ({
    create: state.create,
    createAccepted: state.createAccepted,
    getOne: vi.fn().mockResolvedValue({ data: { id: '1' } }),
    getList: vi.fn().mockResolvedValue({ data: [], total: 0 }),
    getMany: vi.fn().mockResolvedValue({ data: [] }),
    getManyReference: vi.fn().mockResolvedValue({ data: [], total: 0 }),
    update: vi.fn(),
    updateMany: vi.fn(),
    delete: vi.fn(),
    deleteMany: vi.fn(),
  }) as never;

const renderCreate = () =>
  render(
    <AdminContext dataProvider={makeProvider()}>
      <CreateGuesser resource="WebMapService" />
      <LocationProbe />
      <QueryClientProbe />
    </AdminContext>,
  );

const submitTitle = async (title = 'a new service') => {
  const input = await screen.findByRole('textbox');
  fireEvent.change(input, { target: { value: title } });
  fireEvent.click(screen.getByRole('button', { name: /save/i }));
};

beforeEach(() => {
  vi.clearAllMocks();
  state.operation = undefined;
});

/**
 * The registration of a service is answered `202` with the `BackgroundProcess`
 * which creates the record (`AsyncCreateMixin`). The screen must submit through
 * `createAccepted`, tell the user the registration was accepted, and hand the
 * process to the job center - never run react-admin's create, whose cache
 * update would store a service that does not exist yet (#1910).
 */
describe('the create of an asynchronously created resource', () => {
  beforeEach(() => {
    // the schema marker of `AsyncCreateMixin`: the create operation declares
    // the 202 of the BackgroundProcess
    state.operation = { responses: { '202': {} } };
  });

  it('submits through createAccepted and never through the resource create', async () => {
    state.createAccepted.mockResolvedValue({
      data: { id: '79907', stringRepresentation: 'registering a new service' },
      accepted: true,
    });
    renderCreate();
    await submitTitle();

    expect(state.createAccepted).toHaveBeenCalledWith(
      'WebMapService',
      expect.objectContaining({ data: expect.objectContaining({ title: 'a new service' }) }),
    );
    expect(state.create).not.toHaveBeenCalled();
  });

  it('reports the acceptance instead of a creation, opens the job center and leaves for the list', async () => {
    state.createAccepted.mockResolvedValue({ data: { id: '79907' }, accepted: true });
    renderCreate();
    await submitTitle();

    expect(await screen.findByText('backgroundActivity.registrationAccepted')).toBeVisible();
    expect(screen.queryByText(/created/i)).not.toBeInTheDocument();
    expect(state.setOpen).toHaveBeenCalledWith(true);
    expect(await screen.findByTestId('location')).toHaveTextContent('/WebMapService');
  });

  it('caches no record of the resource for an accepted registration', async () => {
    state.createAccepted.mockResolvedValue({ data: { id: '79907' }, accepted: true });
    renderCreate();
    await submitTitle();
    await screen.findByText('backgroundActivity.registrationAccepted');

    // react-admin's create writes the answered record into the getOne cache of
    // the resource; nothing of this submission may end up there - the service
    // exists only once the worker created it
    const cache = queryClient.getQueryCache().getAll()
      .filter((query) => query.queryKey[0] === 'WebMapService');
    expect(cache).toHaveLength(0);
    expect(state.create).not.toHaveBeenCalled();
  });

  it('names the server error of a refused registration instead of staying silent', async () => {
    const csrf = Object.assign(new Error('CSRF Failed: Origin checking failed'), {
      status: 403,
      body: { errors: { root: { serverError: 'CSRF Failed: Origin checking failed' } } },
    }) as RaHttpError;
    state.createAccepted.mockRejectedValue(csrf);
    renderCreate();
    await submitTitle();

    expect(await screen.findByText('CSRF Failed: Origin checking failed')).toBeVisible();
  });

  it('maps the per-field messages of a rejected registration onto the form', async () => {
    const validation = Object.assign(new Error('invalid'), {
      status: 400,
      body: { errors: { title: 'This field may not be blank.' } },
    }) as RaHttpError;
    state.createAccepted.mockRejectedValue(validation);
    renderCreate();
    await submitTitle('');

    expect(await screen.findByText('This field may not be blank.')).toBeVisible();
  });

  it('shows the submit as busy while the registration runs', async () => {
    let resolveSubmission: (value: { data: RaRecord; accepted: boolean }) => void = () => undefined;
    state.createAccepted.mockReturnValue(new Promise((resolve) => { resolveSubmission = resolve; }));
    renderCreate();
    await submitTitle();

    // the save runs inside the form's submit, so react-hook-form's submitting
    // state - and with it the button's spinner - covers the async submission
    expect(await screen.findByRole('progressbar')).toBeInTheDocument();
    resolveSubmission({ data: { id: '79907' }, accepted: true });
  });
});

/**
 * A resource the backend creates synchronously keeps the standard react-admin
 * create: its record is answered by the POST itself and belongs in the cache.
 */
describe('the create of a synchronously created resource', () => {
  beforeEach(() => {
    state.operation = { responses: { '201': {} } };
  });

  it('runs the standard create and reports the creation', async () => {
    state.create.mockResolvedValue({ data: { id: '42', title: 'a new service' } });
    renderCreate();
    await submitTitle();

    expect(state.create).toHaveBeenCalledWith(
      'WebMapService',
      expect.objectContaining({ data: expect.objectContaining({ title: 'a new service' }) }),
    );
    expect(state.createAccepted).not.toHaveBeenCalled();
    expect(await screen.findByTestId('location')).toHaveTextContent('/WebMapService');
  });
});
