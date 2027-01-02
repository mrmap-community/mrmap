import type { Feature } from 'geojson'

import type { RaRecord } from 'react-admin'

import { getCoverageBounds } from '../Explorer/coverage'
import { type ElementListResource } from './config'

/**
 * The relationships which describe an element to a reader, as `include` of the
 * api names them: the keywords a user finds the element by and the reference
 * systems it is stored in. A feature type is answered in its default system, so
 * that one is named apart. The sparse fieldset of a list keeps these out of
 * every row; the panel of details asks for them for the selected element only.
 */
export const RELATIONS_OF_ELEMENT: Record<ElementListResource, string> = {
  Layer: 'keywords,referenceSystems',
  FeatureType: 'keywords,referenceSystems,defaultReferenceSystem',
}

/** the related records of a relationship the api did not necessarily answer */
export const relatedRecords = (value: unknown): RaRecord[] =>
  Array.isArray(value) ? (value as RaRecord[]) : []

/** the name of a related record, whichever attribute the api answered */
export const relatedName = (item: RaRecord): string =>
  (item.stringRepresentation as string) ??
  (item.name as string) ??
  (item.title as string) ??
  `#${String(item.id)}`

/**
 * The reference systems to name: a feature type leads with its default, because
 * that is the system it answers a GetFeature in; a layer has none to lead with.
 */
export const referenceSystemsOf = (
  record: RaRecord,
  isLayer: boolean,
): RaRecord[] => {
  const referenceSystems = relatedRecords(record.referenceSystems)
  const fallback = record.defaultReferenceSystem as RaRecord | null | undefined
  if (isLayer || !fallback) return referenceSystems
  return [
    fallback,
    ...referenceSystems.filter((item) => String(item.id) !== String(fallback.id)),
  ]
}

/** the attribute which states the coverage: the inherited polygon, else the own */
const coverageValueOf = (record: RaRecord): Feature['geometry'] | string | undefined =>
  (record.bboxLatLon ?? record.bbox) as Feature['geometry'] | string | undefined

/** the element's coverage as a geometry for a map, when one is stated */
export const coverageOf = (record: RaRecord): Feature['geometry'] | undefined => {
  // a serialized document arrives as a string too — only the bounds read it,
  // while a map needs the geometry itself
  const geometry = coverageValueOf(record)
  if (typeof geometry !== 'object' || geometry === null) return undefined
  return getCoverageBounds(geometry) ? geometry : undefined
}

/**
 * The coverage in the four degrees of its corners — south, west, north, east —
 * or nothing for an element which states none. The bounds are read from the same
 * attribute a map of the element draws, so the panel and the map never disagree
 * about the extent.
 */
export const coverageBoundsOf = (
  record: RaRecord,
): [number, number, number, number] | undefined => {
  const bounds = getCoverageBounds(coverageValueOf(record))
  if (!bounds) return undefined
  return [
    bounds.getSouth(),
    bounds.getWest(),
    bounds.getNorth(),
    bounds.getEast(),
  ]
}

/** the four degrees of a coverage, without a promise of more digits than it has */
export const coverageLabel = (
  bounds: [number, number, number, number],
): string => bounds.map((degree) => degree.toFixed(4)).join(', ')
