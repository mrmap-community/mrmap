import { type ReactElement, useCallback, useMemo } from 'react';
import {
  Create,
  type CreateProps,
  type HttpError,
  type RaRecord,
  SaveButton,
  SaveContextProvider,
  SimpleForm,
  SimpleFormProps,
  Toolbar,
  useDataProvider,
  useNotify,
  useRedirect,
  useResourceDefinition,
} from 'react-admin';

import { useMutation } from '@tanstack/react-query';

import { useBackgroundJobCenter } from '../../components/Resource/BackgroundProcess/JobCenter/BackgroundJobCenterContext';
import { type BackgroundJobRecord } from '../../components/Resource/BackgroundProcess/JobCenter/jobStore';
import { type CreateAcceptedMethod } from '../../providers/dataProvider';
import useGuesserSuccess from '../hooks/useGuesserSuccess';
import useOperation from '../hooks/useOperation';
import { FieldDefinition } from '../utils';
import GlobalFormError from './GlobalFormError';
import { ReferenceManyErrorsProvider, useReferenceManyErrors } from './ReferenceManyErrorsProvider';
import SchemaFormFields from './SchemaFormFields';


export const CreateToolbar = () => (
  // To support initialize all fields we need to set alwaysEnable to true
  // see https://github.com/marmelab/react-admin/issues/5796
  <Toolbar>
      <SaveButton alwaysEnable />
  </Toolbar>
);

export interface CreateGuesserProps<RecordType extends RaRecord = RaRecord>
    extends Omit<CreateProps<RecordType>, 'children'> {
  defaultValues?: SimpleFormProps['defaultValues']
  toolbar?: ReactElement | false;
  updateFieldDefinitions?: FieldDefinition[];
  referenceInputs?: ReactElement[]
  simpleFormProps?: Partial<SimpleFormProps>
}


/** The fields of a create, rendered by both create paths below so that the
 *  accepted one is never a copy of the standard one (#1910). */
const CreateForm = (
  {
    name,
    toolbar,
    defaultValues,
    simpleFormProps,
    updateFieldDefinitions,
    referenceInputs,
    isPending,
  }: Pick<
    CreateGuesserProps,
    'toolbar' | 'defaultValues' | 'simpleFormProps' | 'updateFieldDefinitions' | 'referenceInputs'
  > & { name: string, isPending?: boolean }
): ReactElement => (
  <SimpleForm
    toolbar={toolbar ?? <CreateToolbar/>}
    defaultValues={defaultValues}
    {...simpleFormProps}
    sx={isPending ? { '& .MuiPaper-root': { opacity: 0.4 } } : undefined}
  >
    <GlobalFormError />
    <SchemaFormFields operationId={`create_${name}`} overrides={updateFieldDefinitions} />
    {referenceInputs}
  </SimpleForm>
);


/** What a `SaveButton type="button"` hands the save of the save context: its
 *  own `transform` and mutation callbacks. The standard create reads them from
 *  `<Create mutationOptions>`; an accepted create runs no create mutation and
 *  has to honor them itself. */
type SaveCallbacks = {
  onSuccess?: (...args: unknown[]) => unknown
  onError?: (...args: unknown[]) => unknown
  transform?: (data: RaRecord) => RaRecord | Promise<RaRecord>
}


/** The form of a create whose record a background process brings into the
 *  world: `AsyncCreateMixin` answers `202` with the `BackgroundProcess`, not
 *  with the service. react-admin's create merges whatever the provider answers
 *  into the `getOne` cache of the resource, which would cache a service that
 *  does not exist yet - so this form submits through `createAccepted` and tells
 *  the user what really happened: the registration was accepted, and the job
 *  center follows the process which makes the record (#1910). */
const AcceptedCreateGuesser = (
  {
    mutationOptions,
    transform,
    toolbar,
    defaultValues,
    updateFieldDefinitions,
    referenceInputs,
    simpleFormProps,
    ...rest
  }: CreateGuesserProps
): ReactElement => {

  const { name, options } = useResourceDefinition({ resource: rest.resource })
  const dataProvider = useDataProvider()
  const notify = useNotify()
  const redirect = useRedirect()
  const { setOpen, track } = useBackgroundJobCenter()
  const { getErrors } = useReferenceManyErrors()
  // an acceptance which answered a record of its own after all is still a
  // creation, and is told as one
  const onSuccess = useGuesserSuccess({ resource: name, action: 'created', redirectTo: rest.redirect, undoable: false });

  const { mutateAsync, isPending } = useMutation({
    mutationFn: (data: RaRecord) =>
      (dataProvider.createAccepted as CreateAcceptedMethod)(name, {
        data,
        meta: { ...mutationOptions?.meta, type: options?.type },
      }),
  })

  const save = useCallback(async (values: RaRecord, callbacks: SaveCallbacks = {}) => {
    const transformValues = callbacks.transform ?? transform
    const data = transformValues ? await transformValues(values) : values
    const callerOnSuccess = (callbacks.onSuccess ?? mutationOptions?.onSuccess) as SaveCallbacks['onSuccess']
    const callerOnError = (callbacks.onError ?? mutationOptions?.onError) as SaveCallbacks['onError']
    try {
      const { data: answered, accepted } = await mutateAsync(data)
      if (!accepted) {
        // the success action of a create, decided as in the standard path: the
        // screen's own when it supplied one, the guesser's while a partial
        // relationship failure of a `ReferenceManyInput` needs its eyes
        if (getErrors().length > 0 || callerOnSuccess === undefined) onSuccess(answered)
        else callerOnSuccess(answered)
        return
      }
      // nothing was created yet - saying "created" would be a lie and
      // redirecting to the record would lead to one that is not there
      notify('backgroundActivity.registrationAccepted', { type: 'info' })
      // the drawer follows the very process this registration started, whether
      // or not the bus ever told this client that it was created
      track(answered as BackgroundJobRecord)
      setOpen(true)
      redirect(rest.redirect ?? 'list', name)
    } catch (error) {
      // a json:api failure arrives with its mapped per-field messages, which
      // the form shows (and `GlobalFormError` the root ones); anything else
      // the user has to be told in words, as react-admin's create would (#1910)
      if (callerOnError !== undefined) await callerOnError(error, { data })
      const fieldErrors = (error as HttpError)?.body?.errors
      if (fieldErrors === undefined || Object.keys(fieldErrors).length === 0) {
        // the screen which took over the failure answers it itself
        if (callerOnError === undefined) {
          notify((error as Error)?.message ?? 'ra.notification.http_error', { type: 'error' })
        }
        return
      }
      return fieldErrors
    }
  }, [
    mutateAsync,
    onSuccess,
    getErrors,
    notify,
    redirect,
    setOpen,
    track,
    rest.redirect,
    name,
    mutationOptions,
    transform,
  ])

  // a stable value: the form reads the save of its context on every render
  const saveContext = useMemo(() => ({ save }), [save]);

  return (
    <Create
      redirect="list"
      {...rest}
    >
      <SaveContextProvider value={saveContext}>
        <CreateForm
          name={name}
          toolbar={toolbar}
          defaultValues={defaultValues}
          simpleFormProps={simpleFormProps}
          updateFieldDefinitions={updateFieldDefinitions}
          referenceInputs={referenceInputs}
          isPending={isPending}
        />
      </SaveContextProvider>
    </Create>
  )
}


const SynchronousCreateGuesser = (
  {
    mutationOptions,
    toolbar,
    defaultValues,
    updateFieldDefinitions,
    referenceInputs,
    simpleFormProps,
    ...rest
  }: CreateGuesserProps
): ReactElement => {

  const { name, options } = useResourceDefinition({ resource: rest.resource })
  const { getErrors } = useReferenceManyErrors();
  const onSuccess = useGuesserSuccess({ resource: name, action: 'created', redirectTo: rest.redirect, undoable: false });

  // be clear that json:api type is always part of mutationOptions so that the dataprovider has all information he needs
  const _mutationOptions: CreateGuesserProps['mutationOptions'] = {
    ...mutationOptions,
    meta: { ...mutationOptions?.meta, type: options?.type },
    onSuccess: (...args) => {
      // Keep partial relationship failures visible even when a screen supplies its own success action.
      if (getErrors().length || !mutationOptions?.onSuccess) return onSuccess(args[0]);
      return mutationOptions.onSuccess(...args);
    },
  }

  return (
    <Create
      redirect="list" // default is edit... but this is not possible on async created resources
      mutationOptions={_mutationOptions}
      {...rest}
    >
      <CreateForm
        name={name}
        toolbar={toolbar}
        defaultValues={defaultValues}
        simpleFormProps={simpleFormProps}
        updateFieldDefinitions={updateFieldDefinitions}
        referenceInputs={referenceInputs}
      />
    </Create>
  )
}


const CreateGuesserBase = (
  props: CreateGuesserProps
): ReactElement => {

  const { name } = useResourceDefinition({ resource: props.resource })
  // the schema is the authority on which creates the backend answers
  // asynchronously: `AsyncCreateMixin` declares the `202` of the
  // `BackgroundProcess` on exactly those create operations
  const createOperation = useOperation(`create_${name}`)
  if (createOperation?.responses !== undefined && '202' in createOperation.responses) {
    return <AcceptedCreateGuesser {...props} />
  }
  return <SynchronousCreateGuesser {...props} />
}


const CreateGuesser = (
  {...rest}: CreateGuesserProps
) => {

  return (
    <ReferenceManyErrorsProvider>
        <CreateGuesserBase {...rest}/>
    </ReferenceManyErrorsProvider>
  )
}




export default CreateGuesser
