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

export interface ElementListConfig {
  resource: ElementListResource
}
