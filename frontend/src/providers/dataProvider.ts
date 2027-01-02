import { CreateResult, GetListResult, GetManyResult, GetOneResult, HttpError, type CreateParams, type DataProvider, type DeleteManyParams, type DeleteParams, type DeleteResult, type GetListParams, type GetManyParams, type GetManyReferenceParams, type GetOneParams, type Identifier, type Options, type RaRecord, type UpdateManyParams, type UpdateParams, type UpdateResult } from 'react-admin';

import axios, { AxiosError } from 'axios';
import jsonpointer from 'jsonpointer';
import { isEqual } from 'lodash';
import OpenAPIClientAxios, { AxiosInstance, AxiosRequestConfig, AxiosResponse, Operation, type ParamsArray, type UnknownParamsObject } from 'openapi-client-axios';

import { type JsonApiDocument, type JsonApiPrimaryData, type JsonApiQueryParams } from '../jsonapi/types/jsonapi';
import { capsulateJsonApiPrimaryData, encapsulateJsonApiDocumentData, encapsulateJsonApiPrimaryData } from '../jsonapi/utils';
import i18nProvider from './i18nProvider';
import { updateSystemTime } from './systemTimeProvider';



export interface SearchOptions {
  targets?: string[];
  [key: string]: unknown;
}

export interface SearchResult {
  id: Identifier;
  type: string;
  url: string;
  content: unknown;
  matches?: unknown;
}

export interface SearchResults { 
  data: SearchResult[]; 
  total: number;
}


export interface RelatedResource {
  resource: string
  id: Identifier
}

/** Answer of a `custom` call: this react-admin version types the data
 * provider with an open index signature instead of a `custom` member, so
 * the project names the contract of its own implementation here. */
export interface CustomResult<T = unknown> {
  data: T
  meta?: unknown
}

/** Options of a `custom` call; `body` is the request document, which
 * react-admin's own Options type reserves for transport bodies. */
export interface CustomCallOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  headers?: Record<string, string>
  signal?: AbortSignal
  [key: string]: unknown
}

/** The signature of the provider's `custom`: `path` is the OpenAPI
 * operation id of the call. */
export type CustomMethod = <T = unknown>(path: string, options?: CustomCallOptions, b?: unknown) => Promise<CustomResult<T>>

export interface GetListJsonApiParams extends GetListParams {
  meta?: {
    relatedResource?: RelatedResource
    jsonApiParams?: JsonApiQueryParams
  }
}

export type ElementListResource = 'Layer' | 'FeatureType'

export interface MrMapDataProvider extends DataProvider {
  countParentServices: (
    resource: ElementListResource,
    filter: Record<string, unknown>,
  ) => Promise<number>
}

export interface CreateJsonApiParams extends CreateParams {
  meta?: {
    /** Post into the related collection, e.g. `POST /organizations/{id}/members`. */
    relatedResource?: RelatedResource
  }
}

/** The socket surface a realtime bus must offer this provider. Owns the
 * declaration instead of deep-importing `react-use-websocket/dist/lib/types`
 * (#1466): that path is internal to the package, and the provider only ever
 * reads `readyState`, sends frames and attaches `onmessage` on it. */
export type RealtimeBus = Pick<WebSocket, 'readyState' | 'send' | 'onmessage'>

export interface JsonApiDataProviderOptions extends Options {
  httpClient: OpenAPIClientAxios
  total?: string
  systemTime?: string
  realtimeBus?: RealtimeBus
}

// 'delete' is what the backend's post_delete signal puts into the event, the
// other spellings are the react-admin realtime convention
type EventTypes = 'created' | 'updated' | 'deleted' | 'delete'

export interface MrMapMessage {
  topic: string
  event: {
    type: EventTypes
    payload: {
      ids: Identifier[]
      records?: JsonApiPrimaryData[]
    }
  }
}

export interface CrudEvent {
  type: EventTypes
  payload: {
    ids: Identifier[] // basic event type https://marmelab.com/react-admin/RealtimeDataProvider.html#crud-events
    records?: RaRecord[] // custom extension to provide the records which are passed by the real time bus
  }
}

export interface CrudMessage {
  topic: string
  event: CrudEvent
}

export interface Subscription {
  topic: string
  callback: (event: CrudEvent) => void
}

class OperationNotFoundError extends Error {
  constructor(operationId: string) {
    super(`Operation '${operationId}' not found.`);
    this.name = "OperationNotFoundError";
  }
}

let subscriptions: Subscription[] = []
let realtimeSocket: WebSocket | undefined = undefined

// The backend sends a message only to the connections that subscribed to its
// topic (notify/consumers.py joins the channel layer group named after the
// topic), so the local subscription list has to be mirrored to the server.
// Topics subscribed while the socket is still connecting are sent when it opens
// (see attachRealtimeOnMessage).
const sendSubscriptionFrame = (topic: string, action: 'subscribe' | 'unsubscribe'): void => {
  if (realtimeSocket?.readyState === WebSocket.OPEN) {
    realtimeSocket.send(JSON.stringify({ action, topic }))
  }
}

const buildFilterParams = (filter: Record<string, unknown>): ParamsArray =>
  Object.entries(filter).map(([filterName, filterValue]) => {
    const name = filterName.includes('_filter_lookup_')
      ? filterName.replace('_filter_lookup_', '.')
      : filterName
    if (Array.isArray(filterValue)) {
      return {
        name: `filter[${name}.in]`,
        value: filterValue.map((value: RaRecord) => value.id).join(','),
      }
    }
    if (filterValue === null) {
      return { name: `filter[${name}]`, value: 'null' }
    }
    if (typeof filterValue === 'object') {
      return { name: `filter[${name}]`, value: JSON.stringify(filterValue) }
    }
    return { name: `filter[${name}]`, value: filterValue as string }
  })

const buildQueryParams = (params: GetListParams | GetManyParams | GetManyReferenceParams) => {
  const parameters: ParamsArray = []

  const relatedResource = params.meta?.relatedResource
  relatedResource && parameters.push({ name: `${relatedResource.resource}Id`, value: relatedResource.id, in: 'path' })

  const hasPagination = "pagination" in params
  const hasSort = "sort" in params && params.sort?.field && params.sort?.field !== ''

  const hasFilter = "filter" in params // GetListParams && GetManyReferenceParams specific
  const hasIds = "ids" in params // GetManyParams specific

  hasPagination && params.pagination !== undefined && parameters.push({ name: 'page[number]', value: params.pagination.page })
  hasPagination && params.pagination !== undefined && parameters.push({ name: 'page[size]', value: params.pagination.perPage })
  hasSort && params.sort !== undefined && parameters.push({ name: 'sort', value: `${params.sort.order === 'ASC' ? '' : '-'}${params.sort.field}` })

  hasFilter && params.filter !== undefined && parameters.push(...buildFilterParams(params.filter))

  // json:api specific stuff like 'include' or 'fields[Resource]'
  Object.entries(params.meta?.jsonApiParams ?? {}).forEach(([key, value]) => { 
    parameters.push({ name: key, value: typeof value === 'string' ? value : '' }) 
  })

  // GetMany request with list of ids as a filter
  if (hasIds) {
    const ids = params.ids.map(value => typeof value === 'object' ? value.id : value)
    parameters.push({ name: 'filter[id.in]', value: ids.join(',') })
  } 

  return parameters
}

const  handleListRequest = async (client: AxiosInstance, conf: AxiosRequestConfig, totalPath: string, systemTimePath: string): Promise<GetListResult> => {
  return await client
  .request(conf)
  .then((response: AxiosResponse) => {
    const jsonApiDocument = response.data as JsonApiDocument
    const resources = jsonApiDocument.data as JsonApiPrimaryData[]
    return {
      data: encapsulateJsonApiDocumentData(jsonApiDocument, resources),
      total: getTotal(jsonApiDocument, totalPath),
      pageInfo: {
        hasNextPage: jsonApiDocument.links && jsonApiDocument.links.next !== null,
        hasPreviousPage: jsonApiDocument.links && jsonApiDocument.links.prev !== null
      },
      meta: {
        systemTime: getSystemTime(jsonApiDocument, systemTimePath)
      }
    }
  })
}

const getTotal = (response: JsonApiDocument, total: string): number => {
  const _total = jsonpointer.get(response, total)
  if (typeof _total === 'string') {
    return Number.parseInt(_total, 10)
  }
  return _total
}


const getSystemTime = (response: JsonApiDocument, systemTime: string): string | undefined => {
  const _systemTime = jsonpointer.get(response, systemTime)
  const fixed = _systemTime?.replace(/(\.\d{3})\d*/, '$1');
  if (fixed === undefined){
    return
  } 
  updateSystemTime(fixed)
  return fixed;
}


const realtimeOnMessage = (event: MessageEvent): void => {
  const data = JSON.parse(event?.data) as MrMapMessage

  const raEvent: CrudEvent = { ...data.event, payload: { ...data.event.payload, records: undefined } }
  raEvent.payload.records = data.event.payload.records?.map(jsonApiPrimaryData => encapsulateJsonApiPrimaryData(undefined, jsonApiPrimaryData))

  // fire callback functions
  subscriptions.filter(
    subscription =>
      subscription.topic === data.topic)
    .forEach(
      observer => { observer.callback(raEvent) })
}

const checkOperationExists = (api: OpenAPIClientAxios, operationId: string): Operation => {
  const operation = api.getOperation(operationId)
  if (operation === undefined) {
    throw new OperationNotFoundError(operationId)
  }
  return operation
}

/** One entry of a json:api `errors` array, read as far as this mapping can use
 *  it: `null`, a bare string or a `source.pointer` which is no text comes from
 *  an upstream proxy, and dereferencing one used to turn the readable refusal
 *  into a TypeError (#1910). */
const jsonApiErrorEntry = (
  entry: unknown,
): { detail?: string; pointer?: string } | undefined => {
  if (typeof entry !== 'object' || entry === null) return undefined
  const { detail, source } = entry as { detail?: unknown; source?: unknown }
  const pointer = (source as { pointer?: unknown } | undefined)?.pointer
  return {
    ...(typeof detail === 'string' && { detail }),
    ...(typeof pointer === 'string' && { pointer }),
  }
}

/** Turns an answered request which failed into the `HttpError` react-admin
 * reads: the json:api error objects become the per-field messages of the form,
 * and the message of the error itself is what the server said.
 *
 * The message matters: react-admin notifies `error.message` when a mutation
 * fails, and axios' own text is "Request failed with status code 403" - which
 * told a user nothing while the body of that very answer named the reason
 * (#1910). The answered response rides along on the error - on the plain path
 * of a malformed body as much as on the mapped one - because
 * `authProvider.checkError` reads the json:api `code` off it, which is how a
 * dead credential is told apart from a refused action (#834). */
const handleJsonApiError = (error: AxiosError): never => {
  // the status the server answered is the contract: `authProvider.checkError`
  // decides on it whether a credential died or an action was refused (#834)
  const status = error.response?.status ?? error.status ?? 400
  const jsonApiErrors = (error.response?.data as JsonApiDocument | undefined)?.errors

  // a body which merely has an `errors` key is not yet a json:api error
  // document: an html gateway page or a malformed body keeps the plain error
  // path below instead of being iterated as if it were one (#1910)
  if (!Array.isArray(jsonApiErrors)) {
    throw Object.assign(new HttpError(error.message, status), { response: error.response })
  }

  // the mapped `errors` object feeds react-admin's per-field messages; the
  // untouched json:api error objects ride along so the record editor's
  // findings rail can show rule id, severity and ISO family (#1245)
  const raErrorPayload: {
    errors: Record<string, string | { serverError: string }>
    jsonApiErrors?: unknown[]
  } = {
    errors: {},
    jsonApiErrors: jsonApiErrors as unknown[],
  }
  const details: string[] = []

  jsonApiErrors.forEach(entry => {
    const jsonApiError = jsonApiErrorEntry(entry)
    if (jsonApiError === undefined) return
    if (jsonApiError.detail !== undefined) details.push(jsonApiError.detail)
    const pointer = jsonApiError.pointer
    if (pointer === undefined || pointer === '' || pointer === '/data') {
      if (jsonApiError.detail === undefined) return
      const previousError = raErrorPayload.errors.root
      const serverError = typeof previousError === 'object'
        ? `${previousError.serverError}\n${jsonApiError.detail}`
        : jsonApiError.detail
      raErrorPayload.errors.root = { serverError }
    } else {
      if (jsonApiError.detail === undefined) return
      // https://jsonapi.org/format/#error-objects
      if (pointer.includes('/data/id')) {
        raErrorPayload.errors['id'] = jsonApiError.detail
      } else {
        const fieldName = pointer.replace('/data/attributes/', '').replace('/data/relationships/', '')
        raErrorPayload.errors[fieldName] = jsonApiError.detail
      }
    }
  })

  const httpError = new HttpError(
    details.length > 0 ? details.join('\n') : error.message,
    status,
    raErrorPayload,
  )
  throw Object.assign(httpError, { response: error.response })
}


const attachLocalHeader = (config: AxiosRequestConfig): AxiosRequestConfig => {
  if (config.headers){
    config.headers = { ...config.headers, "Accept-Language": i18nProvider.getLocale() }
  }
  return config
}

/**
 * The request headers of a data call (#835).
 *
 * Authentication is not one of them any more: the browser session's cookie
 * travels with the request on its own (`withCredentials` in
 * `HttpClientContext`), and the CSRF header of the state-changing ones comes
 * from axios' own `xsrfCookieName`/`xsrfHeaderName` defaults, which read the
 * cookie Django answers. Nothing here may put a credential into a header: what
 * JavaScript can write, JavaScript - or a script injected into this page - can
 * also read.
 */
const attachHeaders = (config: AxiosRequestConfig): AxiosRequestConfig =>
  attachLocalHeader(config)

/** The page size `getMany` never asks for less than. It is a floor and not a
 *  ceiling: the related route inside `getMany` drops `ids` and pages through the
 *  whole related collection, so a page as small as the few ids one screen asked
 *  for would walk that collection in steps of a handful. The records a page
 *  answers that were not asked for are dropped from its result. */
const GET_MANY_MIN_PAGE_SIZE = 1000

/** The json:api type of the answer a create gets when the work behind it runs
 *  in the background: `AsyncCreateMixin` of `backend/extras/viewsets.py`
 *  answers `202 Accepted` with the `BackgroundProcess` which is now asked to
 *  do the work - the services of the registry are created by their task, not
 *  by the request, so the record the POST asked for does not exist yet. */
const BACKGROUND_PROCESS_TYPE = 'BackgroundProcess'

/** Answer of `createAccepted`: the record the api answered, with the identity
 *  it really has, and whether that answer was the `202` of work a background
 *  process still has to finish. */
export interface AcceptedCreateResult {
  data: RaRecord
  accepted: boolean
}

/** The signature of the provider's `createAccepted`; named the way
 *  `CustomMethod` names `custom`, because react-admin types the provider with
 *  an open index signature instead of this member. */
export type CreateAcceptedMethod = (resource: string, params: CreateParams) => Promise<AcceptedCreateResult>

const dataProvider = ({
  total = '/meta/pagination/count',
  systemTime = '/meta/systemTime',
  httpClient,
}: JsonApiDataProviderOptions): MrMapDataProvider => {

  
  const updateResource = async (resource: string, params: UpdateParams, systemTimePath: string): Promise<UpdateResult> => {
    const operationId = `partial_update_${resource}`
    const operation = checkOperationExists(httpClient, operationId)
    const partialData: Partial<RaRecord> = {id: params.id}
    Object.keys(params.data).forEach((key) => {
      if (!Object.hasOwn(params.data, key) && Object.hasOwn(params.previousData, key)) return
      
      if ( !isEqual(params.data[key], params.previousData[key]) ) {
        partialData[key] = params.data[key]
      }
    })

    const conf = httpClient.client.api.getAxiosConfigForOperation(operationId, [{ id: params.id }, { data: capsulateJsonApiPrimaryData(partialData, resource, operation) }, attachHeaders(httpClient.axiosConfigDefaults)])
    return await httpClient.client
      .request(conf)
      .then((response: AxiosResponse) => {
        const jsonApiDocument = response.data as JsonApiDocument
        const jsonApiResource = jsonApiDocument.data as JsonApiPrimaryData
        

        return { 
          data: encapsulateJsonApiPrimaryData(jsonApiDocument, jsonApiResource),
          meta: {
            systemTime: getSystemTime(jsonApiDocument, systemTimePath)
          }
        }
      }).catch((error) => {
        if (axios.isAxiosError(error) && error.status === 400) {
          handleJsonApiError(error)
        }
        throw error
      }) 
  }

  /** The POST of a create and the mapping of an answered failure, shared by
   *  `create` and `createAccepted`: the two differ only in what they make of the
   *  answer, never in how the request is built or in how a refusal is read - a
   *  403 whose body names the reason has to reach the user from both (#1910). A
   *  request which never got an answer travels on as it is, like `update` and
   *  `custom` already do (#1463). */
  const postCreate = async (
    operationId: string,
    resource: string,
    params: CreateParams,
    parameters?: ParamsArray | UnknownParamsObject,
  ): Promise<AxiosResponse> => {
    const operation = checkOperationExists(httpClient, operationId)
    const conf = httpClient.getAxiosConfigForOperation(operationId, [parameters, { data: capsulateJsonApiPrimaryData(params.data, resource, operation) }, attachHeaders(httpClient.axiosConfigDefaults)])

    try {
      return await httpClient.client.request(conf)
    } catch (error) {
      if (axios.isAxiosError(error) && error.response !== undefined) {
        handleJsonApiError(error)
      }
      throw error
    }
  }

  const deleteResource = async (resource: string, params: DeleteParams): Promise<DeleteResult> => {
    const operationId = `destroy_${resource}`
    checkOperationExists(httpClient, operationId)
    
    const conf = httpClient.client.api.getAxiosConfigForOperation(operationId, [{ id: params.id }, undefined, attachHeaders(httpClient.axiosConfigDefaults)])
      return await httpClient.client.request(conf).then(() => {
      return { data: { id: params.id } }
    })
  }
  return {
    countParentServices: async (resource, filter) => {
      const operationId = `count_parent_services_${resource}`
      checkOperationExists(httpClient, operationId)
      const conf = httpClient.getAxiosConfigForOperation(operationId, [
        buildFilterParams(filter),
        undefined,
        attachHeaders(httpClient.axiosConfigDefaults),
      ])
      const response = await httpClient.client.request(conf)
      const count = typeof response.data === 'object' && response.data !== null
        ? (response.data as { count?: unknown }).count
        : undefined
      if (typeof count !== 'number' || !Number.isSafeInteger(count) || count < 0) {
        throw new Error(`Invalid parent service count returned for '${resource}'.`)
      }
      return count
    },

    getList: async (resource: string, params: GetListJsonApiParams) => {
      const relatedResource = params.meta?.relatedResource
      if (relatedResource !== undefined && relatedResource.id === undefined){
        // possible if the getList is called inside a CreateGuesser with a ReferenceManyInput as child component. 
        // Therewhile the parent object isnt created and the getList is called with an undefined id. This results in 404 requests.
        return { data: [], total: 0}
      }
      const operationId = relatedResource === undefined ? `list_${resource}` : `list_related_${resource}_of_${relatedResource.resource}`

      checkOperationExists(httpClient, operationId)
      
      const parameters = buildQueryParams(params)
      const conf = httpClient.getAxiosConfigForOperation(operationId, [parameters, undefined, attachHeaders(httpClient.axiosConfigDefaults)])
      
      return await handleListRequest(httpClient.client, conf, total, systemTime)
    },

    getOne: async (resource: string, params: GetOneParams): Promise<GetOneResult> => {
      if (params.id === undefined) {
        return { data: { id: '' } }
      }
      
      const parameters: ParamsArray = [{
        name: 'id',
        value: params.id,
        in: 'path'
      }]
      // json:api specific stuff like 'include' or 'fields[Resource]'
      Object.entries(params.meta?.jsonApiParams ?? {}).forEach(([key, value]) => { parameters.push({ name: key, value: typeof value === 'string' ? value : '' }) })

      let conf: AxiosRequestConfig;
      try {
        conf = httpClient.getAxiosConfigForOperation(`retrieve_${resource}`, [parameters, undefined, attachHeaders(httpClient.axiosConfigDefaults)])
      } catch {
        // a resource without a retrieve operation has no record to answer; the
        // 404 is the answer react-admin knows what to do with, while an array
        // in place of the record made the screen render as an empty one (#1463)
        throw new HttpError(`Operation 'retrieve_${resource}' not found.`, 404)
      }

      return await httpClient.client.request(conf).then((response: AxiosResponse) => {
        const jsonApiDocument = response.data as JsonApiDocument
        const jsonApiResource = jsonApiDocument.data as JsonApiPrimaryData
        return { 
          data: encapsulateJsonApiPrimaryData(jsonApiDocument, jsonApiResource),
          meta: {
            systemTime: getSystemTime(jsonApiDocument, systemTime)
          }
        }
      })
    },

    getMany: async (resource: string, params: GetManyParams) => {
      const relatedResource = params.meta?.relatedResource
      if (relatedResource !== undefined && relatedResource.id === undefined){
        // possible if the getList is called inside a CreateGuesser with a ReferenceManyInput as child component. 
        // Therewhile the parent object isnt created and the getList is called with an undefined id. This results in 404 requests.
        return { data: []}
      }

      const operationId = 
      relatedResource === undefined 
      ? `list_${resource}` 
      : `list_related_${resource}_of_${relatedResource.resource}`

      checkOperationExists(httpClient, operationId)
      
      const pageSize = Math.max(params.ids.length, GET_MANY_MIN_PAGE_SIZE)
      const gathered: RaRecord[] = []

      // the pages must arrive one after the other, because the next one is only
      // asked for once the last one answered that there is one, so the paging
      // runs as a chain of requests rather than a loop with awaits
      const gatherPage = async (page: number): Promise<void> => {
        // create a mutable copy and remove `ids` when using related routes
        const queryParams: Partial<GetManyParams> & GetListParams = {
          ...params,
          pagination: { page: page, perPage: pageSize },
        }
        if (relatedResource !== undefined) {
          // if the code reaches this point, nested route will be used,
          // which already filters the results by the related resource.
          // No additional id filter is needed in this case. The backend will successfully return
          // the filtered results for the related resource in an efficient way, even if the ids are not provided in the request.
          delete queryParams.ids
        }
        const parameters = buildQueryParams(queryParams)
        const conf = httpClient.getAxiosConfigForOperation(
          operationId, 
          [parameters, undefined, attachHeaders(httpClient.axiosConfigDefaults)]
        )

        const result = await handleListRequest(httpClient.client, conf, total, systemTime)
        gathered.push(...result.data)
        if (result.pageInfo?.hasNextPage ?? false) {
          await gatherPage(page + 1)
        }
      }
      await gatherPage(1)
      
      return {
        data: gathered.filter(record => params.ids.includes(record.id)),
      } as GetManyResult
    },

    getManyReference: async (resource: string, params: GetManyReferenceParams) => {
      const relatedObjects = params.meta?.relatedObjects
      if (Array.isArray(relatedObjects) && relatedObjects.length === 0) { 
        return { data: [], total: 0}
      }
      const relatedResource = params.meta?.relatedResource
      if (relatedResource !== undefined && relatedResource.id === undefined){
        // possible if the getList is called inside a CreateGuesser with a ReferenceManyInput as child component. 
        // Therewhile the parent object isnt created and the getList is called with an undefined id. This results in 404 requests.
        return { data: [], total: 0}
      }
      const operationId = relatedResource === undefined ? `list_${resource}` : `list_related_${resource}_of_${relatedResource.resource}`
      checkOperationExists(httpClient, operationId)
      const _params = {
        ...params,
        ...(relatedResource === undefined && Array.isArray(relatedObjects) && relatedObjects.length > 0 && {
          ids: relatedObjects
        })
      }
      const parameters = buildQueryParams(_params)
      const conf = httpClient.getAxiosConfigForOperation(operationId, [parameters, undefined, attachHeaders(httpClient.axiosConfigDefaults)])

      return await handleListRequest(httpClient.client, conf, total, systemTime)
    },

    create: async (resource: string, params: CreateJsonApiParams): Promise<CreateResult> => {
      const relatedResource = params.meta?.relatedResource
      if (relatedResource !== undefined && relatedResource.id === undefined) {
        // a create into a related collection without its parent would post to
        // a malformed path - unlike a list, which can answer empty while the
        // parent is unknown, a write has no safe degraded form
        throw new Error(`create '${resource}' with an unresolved '${relatedResource.resource}' parent`)
      }
      const operationId = relatedResource === undefined
        ? `create_${resource}`
        : `create_related_${resource}_of_${relatedResource.resource}`

      // the parent of a nested create travels as the path parameter
      // drf-spectacular-jsonapi names `${Related}Id` for the collection
      const parameters = relatedResource === undefined
        ? undefined
        : { [`${relatedResource.resource}Id`]: relatedResource.id }
      const response = await postCreate(operationId, resource, params, parameters)

      if (response.status === 202) {
        // the record of this resource comes into the world in a background
        // process, so the answer carries no id of it - handing the process
        // back would let react-admin cache a record which does not exist.
        // Such a create belongs in `createAccepted` (#1910)
        throw new HttpError(
          `The create of '${resource}' is answered by a background process and must be submitted as an accepted create.`,
          response.status,
        )
      }
      const jsonApiDocument = response.data as JsonApiDocument
      return { data: encapsulateJsonApiPrimaryData(jsonApiDocument, jsonApiDocument.data as JsonApiPrimaryData) }
    },

    /** The create of a resource whose record a background process brings into
     *  the world (`AsyncCreateMixin` of `backend/extras/viewsets.py`): the POST
     *  is answered `202` with the `BackgroundProcess`, not with a record of
     *  `resource`. react-admin's create merges whatever it answers into the
     *  `getOne` cache of the resource, so those screens submit through this
     *  method instead - it answers the truth, the process with its real id and
     *  that nothing exists yet, and refuses an acceptance which names no
     *  process instead of inventing one (#1910). */
    createAccepted: async (resource: string, params: CreateParams): Promise<AcceptedCreateResult> => {
      const response = await postCreate(`create_${resource}`, resource, params)
      const jsonApiDocument = response.data as JsonApiDocument
      const jsonApiResource = jsonApiDocument.data as JsonApiPrimaryData
      if (response.status !== 202) {
        return {
          data: encapsulateJsonApiPrimaryData(jsonApiDocument, jsonApiResource),
          accepted: false,
        }
      }
      if (jsonApiResource?.type !== BACKGROUND_PROCESS_TYPE
        || jsonApiResource.id === undefined || jsonApiResource.id === null || jsonApiResource.id === '') {
        throw new HttpError(
          `The accepted registration of '${resource}' named no background process.`,
          response.status,
        )
      }
      return {
        data: encapsulateJsonApiPrimaryData(jsonApiDocument, jsonApiResource),
        accepted: true,
      }
    },
    update: async (resource: string, params: UpdateParams) =>
      await updateResource(resource, params, systemTime),

    updateMany: async (resource: string, params: UpdateManyParams) => {
      // JSON:API does not support many update in a single transaction, so the
      // updates run one after the other and stop at the first failure; the
      // chained promises keep that order without awaiting in a loop
      const results: Identifier[] = []

      await params.ids.reduce(
        (chain, id) => chain.then(async () => {
          const updated = await updateResource(
            resource,
            {
              id,
              data: params.data,
              previousData: {}
            },
            systemTime
          )
          results.push(updated.data.id)
        }),
        Promise.resolve()
      )

      return { data: results }
    },

    delete: async (resource: string, params: DeleteParams) =>
      await deleteResource(resource, params),
    deleteMany: async (resource: string, params: DeleteManyParams) => {
      // the deletes run one after the other and stop at the first failure, like
      // the updates; the chained promises keep that order without a loop
      const results: Identifier[] = []

      await params.ids.reduce(
        (chain, id) => chain.then(async () => {
          const deleted = await deleteResource(resource, { id })
          results.push(deleted.data.id)
        }),
        Promise.resolve()
      )

      return { data: results }
    },

    // react-admin's escape hatch for POSTs which are not CRUD: `path` is the
    // OpenAPI operation id of the call, so a non-CRUD endpoint such as the
    // schedule draft preview (#1327) still goes through the schema instead
    // of a hand-rolled fetch. `options.body` is the json:api document the
    // caller built; the answer arrives as the encapsulated primary resource.
    custom: async <T = unknown>(path: string, options: CustomCallOptions = {}): Promise<CustomResult<T>> => {
      checkOperationExists(httpClient, path)

      const conf = httpClient.getAxiosConfigForOperation(path, [undefined, options.body === undefined ? undefined : { data: options.body }, attachHeaders(httpClient.axiosConfigDefaults)])

      return await httpClient.client.request(conf).then((response: AxiosResponse) => {
        const jsonApiDocument = response.data as JsonApiDocument
        const jsonApiResource = jsonApiDocument.data as JsonApiPrimaryData
        return {
          data: encapsulateJsonApiPrimaryData(jsonApiDocument, jsonApiResource) as unknown as T,
          meta: {
            systemTime: getSystemTime(jsonApiDocument, systemTime)
          }
        }
      }).catch(error => {
        if (axios.isAxiosError(error) && error.status === 400) {
          handleJsonApiError(error)
        }
        throw error
      })
    },

    // async realtime features
    subscribe: async (topic: string, callback: (event: CrudEvent) => void) => {
      //createRealtimeSocket(realtimeBus)
      const isKnownTopic = subscriptions.some(
        subscription => subscription.topic === topic)
      subscriptions.push({ topic, callback })
      if (!isKnownTopic) {
        sendSubscriptionFrame(topic, 'subscribe')
      }
      return await Promise.resolve({ data: null })
    },
    unsubscribe: async (topic: string, callback: (event: CrudEvent) => void) => {
      subscriptions = subscriptions.filter(
        subscription =>
          subscription.topic !== topic ||
          subscription.callback !== callback
      )
      // only drop the topic when the last observer of it is gone
      if (!subscriptions.some(subscription => subscription.topic === topic)) {
        sendSubscriptionFrame(topic, 'unsubscribe')
      }
      return await Promise.resolve({ data: null })
    },
    publish: async (topic: string, event: CrudEvent) => {
      if (topic === undefined || topic === '') {
        return await Promise.reject(new Error('missing topic'))
      }
      if (event.type === undefined) {
        return await Promise.reject(new Error('missing event type'))
      }
      subscriptions.forEach(
        subscription => {
          topic === subscription.topic &&
            subscription.callback(event)
        }
      )
      return await Promise.resolve({ data: null })
    },
    attachRealtimeOnMessage: async (realtimeBus: WebSocket | undefined) => {
      realtimeSocket = realtimeBus
      if (!realtimeBus) {
        throw new Error('no realtime socket to attach the message handler to')
      }
      realtimeBus.onmessage = realtimeOnMessage
      // the server does not know the topics of a former or still connecting
      // socket, so announce all currently observed ones
      const set = new Set(subscriptions.map(subscription => subscription.topic))
        .forEach(topic => sendSubscriptionFrame(topic, 'subscribe'))
      return await Promise.resolve({data: set})
    },
    search: async (query: string, options?: SearchOptions): Promise<SearchResults>=> {
      const targets = options?.targets || []
      const searchResults: SearchResults = {
        data: [],
        total: 0
      }
      
      // the searches are read-only, so the targets are asked at once; the map
      // keeps the order of the targets within the results
      const found = await Promise.all(targets.map(async (target) => {
        const operationId = `list_${target}` 

        checkOperationExists(httpClient, operationId)
        
        const parameters = buildQueryParams({filter: {search: query}})
        const conf = httpClient.getAxiosConfigForOperation(operationId, [parameters, undefined, attachHeaders(httpClient.axiosConfigDefaults)])
        
        const data = await handleListRequest(httpClient.client, conf, total, systemTime)
        return data.data.map(record => ({
          id: `${target}-${record.id}`,
          type: target,
          url: `/${target}/${record.id}`,
          content: {
            id: record.id,
            label: record.stringRepresentation,
            description: ''
          }
        }))
      }))

      searchResults.data = found.flat()
      searchResults.total = searchResults.data.length

      return searchResults
    }
  }
}

export default dataProvider
