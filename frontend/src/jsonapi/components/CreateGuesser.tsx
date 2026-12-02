import { type ReactElement, useCallback } from 'react';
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


/** The form of a create whose record a background process brings into the
 *  world (`AsyncCreateMixin` of `backend/extras/viewsets.py` answers `202`
 *  with the `BackgroundProcess`). react-admin's create merges whatever the
 *  provider answers into the `getOne` cache of the resource, which would
 *  cache a service that does not exist yet - so this form submits through
 *  `createAccepted` instead and tells the user what really happened: the
 *  registration was accepted, and the job center of #1205 follows the process
 *  which makes the record (#1910). */
const AcceptedCreateGuesser = (
  {
    toolbar,
    defaultValues,
    updateFieldDefinitions,
    referenceInputs,
    simpleFormProps,
    ...rest
  }: CreateGuesserProps
): ReactElement => {

  const { name } = useResourceDefinition({ resource: rest.resource })
  const dataProvider = useDataProvider()
  const notify = useNotify()
  const redirect = useRedirect()
  const { setOpen } = useBackgroundJobCenter()
  // an acceptance which answered a record of its own after all is still a
  // creation, and is told as one
  const onSuccess = useGuesserSuccess({ resource: name, action: 'created', redirectTo: rest.redirect, undoable: false });

  const submission = useMutation({
    mutationFn: (data: RaRecord) =>
      (dataProvider.createAccepted as CreateAcceptedMethod)(name, { data }),
  })
  const { mutateAsync } = submission

  const save = useCallback(async (values: RaRecord) => {
    try {
      const { data, accepted } = await mutateAsync(values)
      if (!accepted) {
        onSuccess(data)
        return
      }
      // nothing was created yet - saying "created" would be a lie and
      // redirecting to the record would lead to one that is not there
      notify('backgroundActivity.registrationAccepted', { type: 'info' })
      setOpen(true)
      redirect(rest.redirect ?? 'list', name)
    } catch (error) {
      // a json:api failure arrives with its mapped per-field messages, which
      // the form shows (and `GlobalFormError` the root ones); anything else
      // the user has to be told in words, as react-admin's create would (#1910)
      const fieldErrors = (error as HttpError)?.body?.errors
      if (fieldErrors === undefined || Object.keys(fieldErrors).length === 0) {
        notify((error as Error)?.message ?? 'ra.notification.http_error', { type: 'error' })
        return
      }
      return fieldErrors
    }
  }, [mutateAsync, onSuccess, notify, redirect, setOpen, rest.redirect, name])

  return (
    <Create
      redirect="list"
      {...rest}
    >
      <SaveContextProvider value={{ save }}>
        <SimpleForm
          toolbar={toolbar ?? <CreateToolbar/>}
          defaultValues={defaultValues}
          {...simpleFormProps}
        >
          <GlobalFormError />
          <SchemaFormFields operationId={`create_${name}`} overrides={updateFieldDefinitions} />
          {referenceInputs}
        </SimpleForm>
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
      <SimpleForm
        toolbar={toolbar ?? <CreateToolbar/>}
        defaultValues={defaultValues}
        {...simpleFormProps}
      >
        <GlobalFormError />
        <SchemaFormFields operationId={`create_${name}`} overrides={updateFieldDefinitions} />
        {referenceInputs}
      </SimpleForm>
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
