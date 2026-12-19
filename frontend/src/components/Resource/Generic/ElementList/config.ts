import type { ReactNode } from 'react'
import type { RaRecord } from 'react-admin'

/** The kinds of elements the registry stores and lists like the services which serve them. */
export type ElementListResource = 'Layer' | 'FeatureType'

/** The service which owns the elements of one kind of element. */
export const SERVICE_OF_ELEMENT_RESOURCE: Record<
  ElementListResource,
  'WebMapService' | 'WebFeatureService'
> = {
  Layer: 'WebMapService',
  FeatureType: 'WebFeatureService',
}

/**
 * What one element list screen is composed from.
 *
 * The element lists share everything the service lists share — a summary above
 * the table, a title first column, the parent service as a link, the details
 * panel and recent changes aside — and differ only in the attributes a row is
 * stored with, the service a row belongs to, and the actions a row offers.
 */
export interface ElementListConfig {
  /** the resource the list asks the api for */
  resource: ElementListResource
  /**
   * The attributes a row is asked for in the sparse fieldset of the list, as
   * the api names them — including the per-resource `capabilities_url` the
   * viewer button of a row needs.
   */
  fields: string[]
  /**
   * The filters the filterset of the resource declares — the names the api
   * answers for `filter[...]`. The tiles above the list only offer the facets
   * this list can actually filter by.
   */
  declaredFilters: string[]
  /**
   * The action a row offers beside the details dialog, e.g. the button which
   * opens the row in the map viewer.
   */
  RowAction?: (props: { record?: RaRecord }) => ReactNode
}
