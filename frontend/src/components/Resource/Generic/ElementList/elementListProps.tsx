import type { ListGuesserProps } from '../../../../jsonapi/components/ListGuesser.js'
import type { StatusFacet } from '../ServiceList/alertFacets.js'
import type { ElementListConfig } from './config.js'

import type { ReactElement, ReactNode } from 'react'
import {
  SearchInput,
  TextField,
  WrapperField,
  useRecordContext,
  useTranslate,
} from 'react-admin'

import { Chip } from '@mui/material'

import JsonApiReferenceField from '../../../../jsonapi/components/ReferenceField.js'
import {
  elementStatus,
  elementStatusColor,
  elementStatusLabel,
} from '../List/historyStatus.js'
import { SERVICE_OF_ELEMENT_RESOURCE } from './config.js'

/** The page size of the element lists — the one of the service lists they mirror. */
export const ELEMENT_LIST_PER_PAGE = 25

/** the order the element lists start at — like the service lists by the title */
export const ELEMENT_LIST_SORT: NonNullable<ListGuesserProps['sort']> = {
  field: 'title',
  order: 'ASC',
}

/** The columns the api allows to order the element lists by (`ordering_fields` of registry/views/service.py). */
const SORTABLE_FIELDS = new Set(['id', 'title', 'abstract', 'hits', 'date_stamp'])

/**
 * The facets offered above the lists of layers and feature types, mirroring the
 * status tiles of the service lists: each facet answers one human-readable
 * state with a filter the filterset of the resource declares — `is_broken` and
 * `is_active` are declared by `LayerFilterSet` of registry/filters/service.py.
 * `FeatureTypeFilterSet` declares neither, so the list of feature types answers
 * its summary without facets, which `elementFacetsFor` enforces.
 */
export const ELEMENT_FACETS: StatusFacet[] = [
  { key: 'broken', filter: { is_broken: true } },
  { key: 'inactive', filter: { is_active: false } },
]

/** The filter keys the facets answer, which the tiles count on their own. */
export const ELEMENT_FACET_KEYS: string[] = ELEMENT_FACETS.flatMap(
  (facet) => Object.keys(facet.filter ?? {}),
)

/** The facets of one list: only the ones its filterset declares filters for. */
export const elementFacetsFor = (declaredFilters: string[]): StatusFacet[] =>
  ELEMENT_FACETS.filter((facet) =>
    Object.keys(facet.filter ?? {}).every((key) => declaredFilters.includes(key)),
  )

/** The state of the row in the words and colors shared with the details panel. */
const ElementStatusChip = () => {
  const record = useRecordContext()
  const translate = useTranslate()
  const status = elementStatus(record)
  if (status === undefined || record === undefined) return null
  return (
    <Chip
      size="small"
      label={elementStatusLabel(status, translate)}
      color={elementStatusColor(status)}
      variant="outlined"
    />
  )
}

/**
 * The columns of the lists of layers and feature types, mirroring the columns
 * of the service lists: the human-readable title with the emphasis of its own
 * first — an element is found by its name, not by its number — then the
 * description, the owning service as a link to its screen, the state and the
 * last change. The technical uuid comes last, in the quiet type of a value
 * which is looked up rather than read; it is copied from the details panel.
 *
 * Only columns the api allows to order by are sortable. The owning service is
 * a belongs-to relationship answered by the api, so the reference display
 * renders its title from the included resource.
 */
export const elementListColumns = (
  config: ElementListConfig,
): ReactElement[] => {
  const serviceResource = SERVICE_OF_ELEMENT_RESOURCE[config.resource]
  const keys = `elementList.columns`
  // only layers answer the states `is_active` and `is_broken`; a feature type
  // would show an empty column for a state it does not have
  const answersStatus = config.declaredFilters.some((key) =>
    ELEMENT_FACET_KEYS.includes(key),
  )
  return [
    <TextField
      key="title"
      source="title"
      label={`${keys}.title`}
      sortable={SORTABLE_FIELDS.has('title')}
      sx={{
        fontWeight: 600,
        '& span.MuiTypography-root': { fontWeight: 600 },
      }}
    />,
    <TextField
      key="abstract"
      source="abstract"
      label={`${keys}.abstract`}
      sortable={SORTABLE_FIELDS.has('abstract')}
      sx={{
        // two lines of the description, then the details panel answers the
        // whole of it — a wrapped cell keeps the table inside its container
        // where a nowrap cell would push it beyond a narrow screen
        display: '-webkit-box',
        overflow: 'hidden',
        WebkitBoxOrient: 'vertical',
        WebkitLineClamp: 2,
      }}
    />,
    <JsonApiReferenceField
      key="service"
      source="service"
      reference={serviceResource}
      label={`${keys}.service`}
      sortable={false}
    />,
    ...(answersStatus
      ? [
          <WrapperField
            key="status"
            source="isBroken"
            label={`${keys}.status`}
            sortable={false}
          >
            <ElementStatusChip />
          </WrapperField>,
        ]
      : []),
    <TextField
      key="hits"
      source="hits"
      label={`${keys}.hits`}
      sortable={SORTABLE_FIELDS.has('hits')}
    />,
    <TextField
      key="date_stamp"
      source="dateStamp"
      label={`${keys}.dateStamp`}
      sortable={SORTABLE_FIELDS.has('date_stamp')}
    />,
    <TextField
      key="id"
      source="id"
      label={`${keys}.id`}
      sortable={SORTABLE_FIELDS.has('id')}
      // the technical identifier stays readable instead of forcing the table
      // wider than its container; the details panel copies it in full
      sx={{
        color: 'text.secondary',
        fontVariantNumeric: 'tabular-nums',
        fontSize: 'smaller',
        letterSpacing: '0.02em',
        overflowWrap: 'anywhere',
        whiteSpace: 'normal',
      }}
    />,
  ]
}

/**
 * The react-admin properties of the element lists which the shared element
 * list screen and its specs answer — mirrors `serviceListProps` of the service
 * lists, including the sparse fieldset which names the per-resource
 * capabilities url the viewer button of a row needs and the list filter which
 * keeps the update candidates out, like the service lists do.
 */
export const elementListProps = (
  config: ElementListConfig,
): Omit<ListGuesserProps, 'resource'> => ({
  columns: elementListColumns(config),
  additionalFilters: [
    { component: SearchInput, props: { source: 'search', alwaysOn: true } },
  ],
  filter: { is_update_candidate: false },
  sort: ELEMENT_LIST_SORT,
  perPage: ELEMENT_LIST_PER_PAGE,
  dataGridProps: {
    sx: {
      // the table has no fixed width: `tableLayout: auto` of the datagrid
      // gives every column the width its content needs and the table the width
      // the list has, so a narrow screen narrows the table instead of pushing
      // the list sideways. Only the columns whose content cannot wrap answer a
      // minimum; the wrapper scrolls those few pixels, never the page.
      '& .RaDatagrid-tableWrapper': { maxWidth: '100%', overflowX: 'auto' },
      '& .RaDatagrid-headerCell': { whiteSpace: 'nowrap' },
      '& .column-title': { minWidth: 160 },
      '& .column-abstract': { maxWidth: 360 },
      '& .column-service': { minWidth: 120 },
      '& .column-hits': { minWidth: 64 },
      '& .column-dateStamp': { minWidth: 116, whiteSpace: 'nowrap' },
      '& .column-id': { minWidth: 120 },
      '& .RaDatagrid-rowCell:last-child': { whiteSpace: 'nowrap' },
    },
  },
  queryOptions: {
    meta: {
      jsonApiParams: {
        [`fields[${config.resource}]`]: config.fields.join(','),
      },
    },
  },
})

/** the action column content — the shared row action of the screen */
export const elementRowActions = (config: ElementListConfig): ReactNode =>
  config.RowAction ? <config.RowAction /> : undefined
