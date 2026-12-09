import type { HttpError as RaHttpError, RaRecord } from 'react-admin';
import { AdminContext, Notification, ResourceDefinitionContextProvider, SaveButton, TextInput, Toolbar } from 'react-admin';
import { MemoryRouter, useLocation } from 'react-router-dom';

import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import polyglotI18nProvider from 'ra-i18n-polyglot';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '../../i18n/en';
import CreateGuesser from './CreateGuesser';

const state = vi.hoisted(() => ({
  /** the create operation of the resource under test, as the schema answers it */
  operation: undefined as { responses?: Record<string, unknown> } | undefined,
  create: vi.fn(),
  createAccepted: vi.fn(),
  setOpen: vi.fn(),
  track: vi.fn(),
}));

vi.mock('../hooks/useOperation', () => ({
  default: () => state.operation,
}));
vi.mock('./SchemaFormFields', () => ({
  default: () => <TextInput source="title" />,
}));
vi.mock('../../components/Resource/BackgroundProcess/JobCenter/BackgroundJobCenterContext', () => ({
  useBackgroundJobCenter: () => ({ setOpen: state.setOpen, track: state.track }),
}));

/** the answer of the shipped catalog to an accepted registration - what the
 *  user of #1910 never saw: neither this nor the reason of a refused one */
const ACCEPTED = 'The registration was accepted and runs in the background. The job center follows its progress.';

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

const renderCreate = (props: Parameters<typeof CreateGuesser>[0] = {}) =>
  render(
    <MemoryRouter>
      <AdminContext
        dataProvider={makeProvider()}
        i18nProvider={polyglotI18nProvider(() => en, 'en')}
      >
        {/* the app registers every resource of the openapi document, and the
            guesser reads the name and the json:api type of its create from
            that definition - without it there is no create operation to post */}
        <ResourceDefinitionContextProvider definitions={{
          WebMapService: { name: 'WebMapService', hasList: true, hasCreate: true, hasEdit: true, hasShow: true, options: { label: 'WebMapService', type: 'WebMapService' } },
        }}>
          <CreateGuesser resource="WebMapService" {...props} />
        </ResourceDefinitionContextProvider>
        {/* the toasts of the app: without this component the answer of a
            submission is queued but never told to the user */}
        <Notification />
        <LocationProbe />
        <QueryClientProbe />
      </AdminContext>
    </MemoryRouter>,
  );

const submitTitle = async (title = 'a new service') => {
  const input = await screen.findByRole('textbox');
  fireEvent.change(input, { target: { value: title } });
  fireEvent.click(screen.getByRole('button', { name: /save/i }));
};

/** the submission of a form is asynchronous through react-hook-form, the
 *  mutation and the redirect - a spec asks for what the user sees, which is
 *  what tells a submission which ran from one which was only started */
const submitted = async () => {
  await waitFor(() => expect(state.createAccepted).toHaveBeenCalled());
};

/** the probe of the router is rendered from the first render on, so asking for
 *  it tells nothing - a spec has to ask for the path the redirect of the
 *  submission leads to, which the router commits only after the mutation resolved.
 *  an anchored regexp keeps the question at the exact route the screen leaves for,
 *  so a redirect to the record's show page does not answer it as well */
const expectRedirectTo = (path: string | RegExp) =>
  waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent(path));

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

  const process = { id: '79907', status: 'pending', processType: 'registration' };

  it('submits through createAccepted and never through the resource create', async () => {
    state.createAccepted.mockResolvedValue({
      data: { ...process, stringRepresentation: 'registering a new service' },
      accepted: true,
    });
    renderCreate();
    await submitTitle();
    await submitted();

    expect(state.createAccepted).toHaveBeenCalledWith(
      'WebMapService',
      expect.objectContaining({ data: expect.objectContaining({ title: 'a new service' }) }),
    );
    expect(state.create).not.toHaveBeenCalled();
  });

  it('reports the acceptance instead of a creation, opens the job center and leaves for the list', async () => {
    state.createAccepted.mockResolvedValue({ data: process, accepted: true });
    renderCreate();
    await submitTitle();

    expect(await screen.findByText(ACCEPTED)).toBeVisible();
    expect(screen.queryByText(/created/i)).not.toBeInTheDocument();
    expect(state.setOpen).toHaveBeenCalledWith(true);
    await expectRedirectTo(/^\/WebMapService$/);
  });

  it('hands the process the api answered to the job center, by its real identity', async () => {
    state.createAccepted.mockResolvedValue({ data: process, accepted: true });
    renderCreate();
    await submitTitle();
    await screen.findByText(ACCEPTED);

    // the drawer follows the very process of this registration - not a copy of
    // the submitted service and not an id invented for an answer without one
    expect(state.track).toHaveBeenCalledWith(expect.objectContaining({ id: '79907' }));
  });

  it('caches no record of the resource for an accepted registration', async () => {
    state.createAccepted.mockResolvedValue({ data: process, accepted: true });
    renderCreate();
    await submitTitle();
    await screen.findByText(ACCEPTED);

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
    expect(state.setOpen).not.toHaveBeenCalled();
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
    expect(screen.queryByText(ACCEPTED)).not.toBeInTheDocument();
  });

  it('shows the submit as busy while the registration runs', async () => {
    let resolveSubmission: (value: { data: RaRecord; accepted: boolean }) => void = () => undefined;
    state.createAccepted.mockReturnValue(new Promise((resolve) => { resolveSubmission = resolve; }));
    renderCreate();
    await submitTitle();

    // the save runs inside the form's submit, so react-hook-form's submitting
    // state - and with it the button's spinner - covers the async submission
    expect(await screen.findByRole('progressbar')).toBeInTheDocument();
    resolveSubmission({ data: process, accepted: true });
    await screen.findByText(ACCEPTED);
  });

  /**
   * The save button of a dialog header is a `SaveButton type="button"`: it does
   * not submit the surrounding form, it calls the save of the save context with
   * its own `transform` and mutation callbacks. The accepted form runs no
   * react-admin create mutation, so it has to honor those itself (#1910).
   */
  it('honors the transform and the success callback of a header save button', async () => {
    const transform = vi.fn((values: RaRecord) => ({ ...values, title: values.title.trim() }));
    const onSuccess = vi.fn();
    state.createAccepted.mockResolvedValue({ data: { id: '42', title: 'x' }, accepted: false });
    renderCreate({
      toolbar: (
        <Toolbar>
          <SaveButton type="button" alwaysEnable transform={transform} mutationOptions={{ onSuccess }} />
        </Toolbar>
      ),
    });
    await submitTitle('  x  ');
    await submitted();

    expect(transform).toHaveBeenCalledWith(expect.objectContaining({ title: '  x  ' }));
    expect(state.createAccepted).toHaveBeenCalledWith(
      'WebMapService',
      expect.objectContaining({ data: expect.objectContaining({ title: 'x' }) }),
    );
    // one click, one request - the header button must not submit twice
    expect(state.createAccepted).toHaveBeenCalledTimes(1);
    // an answer which carries a record of its own is a creation, and the
    // screen's own success action answers it
    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(expect.objectContaining({ id: '42' })));
    expect(screen.queryByText(ACCEPTED)).not.toBeInTheDocument();
  });
});

/**
 * A resource the backend creates synchronously keeps react-admin's create: its
 * record is answered by the POST itself and belongs in the cache.
 */
describe('the create of a synchronously created resource', () => {
  beforeEach(() => {
    state.operation = { responses: { '201': {} } };
  });

  it('runs the standard create and reports the creation', async () => {
    state.create.mockResolvedValue({ data: { id: '42', title: 'a new service' } });
    renderCreate();
    await submitTitle();

    await waitFor(() => expect(state.create).toHaveBeenCalledWith(
      'WebMapService',
      expect.objectContaining({ data: expect.objectContaining({ title: 'a new service' }) }),
    ));
    expect(state.createAccepted).not.toHaveBeenCalled();
    await expectRedirectTo(/^\/WebMapService$/);
  });
});
