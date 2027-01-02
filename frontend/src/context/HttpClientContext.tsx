import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ReadyState } from 'react-use-websocket';

import axios, { AxiosError, AxiosHeaders, type AxiosRequestConfig } from 'axios';
import OpenAPIClientAxios, { OpenAPIV3, OpenAPIV3_1 } from 'openapi-client-axios';

import { JsonApiMimeType } from '../jsonapi/types/jsonapi';
import { LOCALE_STORAGE_NAME } from '../providers/i18nProvider';

export enum HttpClientStatus {
  Idle = 'idle',
  DownloadingSchema = 'downloading-schema',
  InitializingClient = 'initializing-client',
  Ready = 'ready',
  Error = 'error',
}


export interface HttpClientContextType {
  api?: OpenAPIClientAxios
  init: (locale: string) => void
  isPending: boolean
  status: HttpClientStatus
  error: AxiosError | undefined
  realtimeIsReady: ReadyState
  setRealtimeIsReady: (readyState: ReadyState) => void
}


// The api lives on the origin the browser used to open this page (#1873). The
// bundle used to carry the deployment's address compiled in from
// ``VITE_API_BASE_URL`` / ``VITE_API_PORT`` / ``VITE_API_SCHEMA``, which made
// the app reachable under exactly the one hostname ``EXTERNAL_BASE_URL``
// happened to have while the image was built: opened as ``localhost`` on a
// stack baked for ``127.0.0.1``, every first-party request became cross-origin
// and CSP ``connect-src 'self'`` of the edge (docker/nginx/mrmap.conf) killed
// the schema fetch before it left the browser - a healthy api reported as
// "Connection failed / Network Error", with nothing in any server log. The
// shipped topology makes the absoluteness unnecessary: the same edge serves
// the SPA and proxies ``/api``, ``/ws`` and ``/mrmap-proxy``, so which name a
// deployment answers is a routing question of the edge, never a build input.
//
// The three values stay as the override for a topology where the api really
// does live on another origin: the vite dev server of ``npm run dev`` proxies
// nothing, so ``frontend/.env.development`` names the backend on ``:8001``
// there. Nothing of the shipped stack passes them any more, which is what makes every
// first-party fetch same-origin and ``connect-src 'self'`` satisfiable under
// any hostname. A trailing slash would turn axios' ``baseURL + url`` join into
// ``//api/...``, hence the strip.
const { VITE_API_SCHEMA, VITE_API_BASE_URL, VITE_API_PORT } = import.meta.env;

// The three values of one topology only, so they are checked as a set: a half
// configured base would hand axios something like "undefined://undefined:8001".
export const apiBaseUrlFrom = (
  schema?: string,
  base?: string,
  port?: string,
  pageOrigin?: string,
) => {
  const origin = schema && base && port
    ? `${schema}://${base}:${port}`
    : (pageOrigin ?? '')
  // loop, not /\/+$/, which backtracks over a long slash run of an
  // operator-supplied VITE_API_PORT for every start position
  let stripped = origin;
  while (stripped.endsWith('/')) {
    stripped = stripped.slice(0, -1);
  }
  return stripped;
}

export const API_BASE_URL = apiBaseUrlFrom(
  VITE_API_SCHEMA, VITE_API_BASE_URL, VITE_API_PORT, window.location.origin)


export const axiosDefaultsFor = (baseURL: string): AxiosRequestConfig => ({
  baseURL,
  headers: new AxiosHeaders(
    {
      Accept: JsonApiMimeType,
      'Content-Type': JsonApiMimeType,
    }
  ),
  // The browser session of #835 is the credential of every call this client
  // makes: the cookie travels with the request (also where the API base URL is
  // written as its own origin) and axios repeats the CSRF cookie in the header
  // Django reads for state-changing verbs. The names are the backend's
  // `CSRF_COOKIE_NAME`/`CSRF_HEADER_NAME`, so they are spelled once, here.
  withCredentials: true,
  // Axios passes the resolved request URL here. Trust the configured API
  // origin even when Vite serves the page from a different port.
  withXSRFToken: ({ url }) => url !== undefined &&
    new URL(url, window.location.href).origin === new URL(baseURL).origin,
  xsrfCookieName: 'csrftoken',
  xsrfHeaderName: 'X-CSRFToken',
})



export const HttpClientContext = createContext<HttpClientContextType|undefined>(undefined)


const currentLocale = () => localStorage.getItem(LOCALE_STORAGE_NAME) ?? 'en'

// One document fetch per locale for the whole application, shared by every
// mount (including React StrictModes double invocation and the retry loop):
// the schema is megabytes and the boot must not multiply that download.
let documentFetch:
  | { locale: string, promise: Promise<OpenAPIV3.Document | OpenAPIV3_1.Document> }
  | undefined

const fetchSchemaDocument = (locale: string) => {
  if (documentFetch?.locale === locale) {
    return documentFetch.promise
  }
  // A plain GET so the browser cache answers within its max-age without
  // touching the network; the lang parameter keeps both the browser cache
  // and the backend generation cache keyed by the language.
  const promise = axios
    .get(`${API_BASE_URL}/api/schema`, {
      params: { lang: locale },
      headers: new AxiosHeaders({ 'Accept-Language': locale }),
      responseType: 'json',
    })
    .then((response) => response.data as OpenAPIV3.Document | OpenAPIV3_1.Document)
  documentFetch = { locale, promise }
  // a failed fetch must be retryable: drop the memo when it rejected
  promise.catch(() => {
    if (documentFetch?.promise === promise) {
      documentFetch = undefined
    }
  })
  return promise
}


export const HttpClientBase = ({ children }: import("react").PropsWithChildren): ReactNode => {
  const [api, setApi] = useState<OpenAPIClientAxios>()
  const [document, setDocument] = useState<OpenAPIV3.Document | OpenAPIV3_1.Document>()
  const [error, setError] = useState<AxiosError>();
  const [isPending, setIsPending] = useState<boolean>(false)
  const [realtimeIsReady, setRealtimeIsReady] = useState<ReadyState>(ReadyState.UNINSTANTIATED)
  const [status, setStatus] = useState<HttpClientStatus>(HttpClientStatus.Idle)
  const retryDelay = useRef(2000)

  useEffect(()=>{
    setDocument(undefined)
  },[])

  const initialize = useCallback((locale: string = currentLocale())=>{
    setIsPending(true)
    setStatus(HttpClientStatus.DownloadingSchema)
    fetchSchemaDocument(locale)
    .then((definition) => {
      // the API answered, so the next outage starts waiting from the front
      retryDelay.current = 2000
      setDocument(definition)
    }).catch((error) => { 
      setError(error); 
      setStatus(HttpClientStatus.Error)
    
      console.error(
        "error during download of the openapi schema", 
        error
      )
    })
  },[setError, setDocument])

  useEffect(() => {
    if (document === undefined && error === undefined) {     
      initialize()
    }
  }, [document, error, initialize])

  useEffect(()=>{
    if(error?.code !== 'ERR_NETWORK'){
      return
    }
    // while the backend is cold, every retry is a megabyte transfer (and
    // maybe a generation): wait progressively longer instead of hammering
    // the endpoint every two seconds. The ladder is not reset here: clearing
    // the error to retry passes through this branch with no error at all,
    // which would put the waiting back to its start on every single retry.
    // A reachable API resets it where it proves it - in the answer (#1337).
    const timeout = window.setTimeout(() => {
      retryDelay.current = Math.min(retryDelay.current * 2, 30000)
      setError(() => undefined);
    }, retryDelay.current);

    return () => window.clearTimeout(timeout);
  },[error])

  useEffect(()=>{
    if (document === undefined) {
      return
    }

    setIsPending(true)
    setStatus(HttpClientStatus.InitializingClient)

    new OpenAPIClientAxios({ 
      definition: document, 
      axiosConfigDefaults: axiosDefaultsFor(API_BASE_URL)
    })
    .init()
    .then((client) => {
        setApi(client.api)
        setStatus(HttpClientStatus.Ready)
    })
    .catch((error) => {
      setError(error);
      setStatus(HttpClientStatus.Error)
      console.error(
        "error during initialize axios openapi client", 
        error
      )
    })
    .finally(() => setIsPending(false))
    
  },[document])

  const value = useMemo<HttpClientContextType>(() => ({
    api,
    init: initialize,
    isPending,
    status,
    error,
    realtimeIsReady,
    setRealtimeIsReady,
  }), [
    api,
    isPending,
    status,
    error,
    realtimeIsReady,
    initialize,
  ])

  return (
    <HttpClientContext.Provider value={value}>
      {children}
    </HttpClientContext.Provider>
  )
}

export const  useHttpClientContext = (): HttpClientContextType => {
  const context = useContext(HttpClientContext)
  if (context === undefined) {
    throw new Error('HttpClientContext must be inside a HttpClientBase')
  }
  return context
}
