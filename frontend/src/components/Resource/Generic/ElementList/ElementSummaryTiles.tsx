import { useMemo, type ComponentType } from 'react'
import { useListContext, useTranslate } from 'react-admin'

import BlockIcon from '@mui/icons-material/Block'
import CategoryIcon from '@mui/icons-material/Category'
import DnsIcon from '@mui/icons-material/Dns'
import ReportProblemIcon from '@mui/icons-material/ReportProblem'
import {
  Card,
  Stack,
  Tooltip,
  Typography,
  type SvgIconProps,
} from '@mui/material'

import { Count } from '../../../../jsonapi/components/Count'
import { type ElementListResource } from '../../../../providers/dataProvider'
import {
  type StatusFacet,
  queryOfList,
  withoutAlertKeys,
} from '../ServiceList/alertFacets'
import { ELEMENT_FACET_KEYS } from './elementListProps'
import ParentServiceCount from './ParentServiceCount'

/** what a tile above the list of elements counts */
export interface ElementSummaryTile {
  /** the key of the label of the tile */
  key: string
  /** the state of the element the tile counts, all of them when unset */
  filter?: Record<string, boolean>
  /** the icon which marks the tile, so a state is read before its label is */
  icon: ComponentType<SvgIconProps>
  /** the color of that icon, which is the color of the state of the tile */
  color: 'primary' | 'success' | 'info' | 'warning'
}

/** the icon and the color of the tile which counts one state of an element */
const ELEMENT_TILE_STATE: Record<
  string,
  { icon: ComponentType<SvgIconProps>; color: ElementSummaryTile['color'] }
> = {
  broken: { icon: ReportProblemIcon, color: 'warning' },
  inactive: { icon: BlockIcon, color: 'info' },
}

/**
 * The states the tiles above the list of elements count.
 *
 * Mirrors `summaryTiles` of the service lists: every tile counts the resource
 * of the list itself by the query the list answers — the search and the chosen
 * filters included — narrowed to the state of the tile, so a tile answers the
 * same number of elements as the rows of the list do. The facets of the
 * elements are named by the attributes of the elements themselves
 * (`is_broken` and `is_active` of registry/filters/service.py).
 */
export const elementSummaryTiles = (
  facets: StatusFacet[] = [],
): ElementSummaryTile[] => [
  { key: 'total', icon: CategoryIcon, color: 'primary' },
  { key: 'parentServices', icon: DnsIcon, color: 'info' },
  ...facets.map(
    (facet): ElementSummaryTile => ({
      key: facet.key,
      filter: facet.filter,
      icon: ELEMENT_TILE_STATE[facet.key].icon,
      color: ELEMENT_TILE_STATE[facet.key].color,
    }),
  ),
]

/**
 * The filters a tile is counted by, which are the filters its link opens.
 *
 * A tile narrows the query of the list to the state of the tile and by nothing
 * else which answers a state of an element — the same rule the tiles of the
 * service lists follow, so a tile and the rows below it always answer the same
 * records. The filter the list applies on its own stays with the tile, because
 * the rows are narrowed by it too.
 */
export const filterOfElementTile = (
  tile: ElementSummaryTile,
  scope: Record<string, unknown>,
): Record<string, unknown> => ({ ...scope, ...tile.filter })

/**
 * How many elements the current filters answer, per state.
 *
 * Every tile is a count of the resource of the list and nothing else: the
 * elements are counted by the query of the list — the filters a user chose and
 * the filter the list applies on its own — narrowed to the state of the tile.
 * Because a count is asked from the api, a tile answers the same number of
 * elements as the rows of the list do, and a count the api refuses is marked
 * instead of answered as none. The link of a tile opens the list filtered to
 * the state of the tile, the way the tiles of the service lists do.
 */
const ElementSummaryTiles = ({
  facets = [],
}: {
  /** the facets which the filterset of the resource of the screen declares */
  facets?: StatusFacet[]
}) => {
  const { filter, filterValues, resource } = useListContext()
  const translate = useTranslate()

  const parentServiceFilter = useMemo(
    () => queryOfList(filter, filterValues),
    [filter, filterValues],
  )
  // the query of the list, minus the states which the tiles answer themselves
  const scope = useMemo(() => {
    const query = withoutAlertKeys(queryOfList(filter, filterValues))
    return Object.fromEntries(
      Object.entries(query).filter(([key]) => !ELEMENT_FACET_KEYS.includes(key)),
    )
  }, [filter, filterValues])

  const tiles = useMemo(() => elementSummaryTiles(facets), [facets])

  if (!isElementListResource(resource)) return null

  return (
    <Stack
      sx={{
        display: 'grid',
        gridTemplateColumns: {
          xs: 'minmax(0, 1fr)',
          sm: 'repeat(2, minmax(0, 1fr))',
          lg: 'repeat(4, minmax(0, 1fr))',
        },
        width: '100%',
        gap: 2,
      }}
    >
      {tiles.map((tile) => (
        <Card key={tile.key} variant="outlined" sx={{ p: 2, minWidth: 0 }}>
          <Stack
            direction="row"
            spacing={1.5}
            sx={{ alignItems: 'center', height: '100%' }}
          >
            <tile.icon color={tile.color} />
            <Stack sx={{ minWidth: 0 }}>
              <Tooltip
                title={translate(
                  `elementList.tiles.hints.${tile.key}`,
                )}
              >
                <Typography
                  variant="body2"
                  color="text.secondary"
                  sx={{ overflowWrap: 'anywhere' }}
                >
                  {translate(`elementList.tiles.${tile.key}`)}
                </Typography>
              </Tooltip>
              {tile.key === 'parentServices' ? (
                <ParentServiceCount
                  resource={resource}
                  filter={parentServiceFilter}
                />
              ) : (
                <Count
                  resource={resource}
                  filter={filterOfElementTile(tile, scope)}
                  link
                  variant="h5"
                  refetchInterval={60000}
                />
              )}
            </Stack>
          </Stack>
        </Card>
      ))}
    </Stack>
  )
}

export default ElementSummaryTiles

const isElementListResource = (
  resource: string,
): resource is ElementListResource =>
  resource === 'Layer' || resource === 'FeatureType'
