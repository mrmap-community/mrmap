import { useResourceContext, useTranslate, type ListProps } from 'react-admin'

import { Box, Stack, Typography } from '@mui/material'

import ListWithDialogs from '../../../../jsonapi/components/ListWithDialogs'
import { type ElementListConfig } from './config'
import { elementFacetsFor, elementListProps, elementRowActions } from './elementListProps'
import ElementSummaryTiles from './ElementSummaryTiles'

export interface ElementListProps extends Partial<ListProps> {
  /** what differs of this list from the list of the other kind of element */
  config: ElementListConfig
}

/**
 * The header of a screen of elements: the name of the kind of element and
 * what the screen manages, above the tiles which count the elements by their
 * states — the same composition the screens of the registered services use.
 */
const ElementHeader = ({ config }: { config: ElementListConfig }) => {
  const translate = useTranslate()
  const resource = useResourceContext()
  return (
    <Stack spacing={2} sx={{ mx: 2, minWidth: 0 }}>
      <Box>
        <Typography variant="h4">
          {translate(`resources.${resource}.plural`)}
        </Typography>
        <Typography color="textSecondary">
          {translate(`resources.${resource}.listSubheader`)}
        </Typography>
      </Box>
      {/* the tiles count the states the filterset of the resource declares -
          the same answer which gives the facets, so a tile never filters by
          a name the api would ignore */}
      <ElementSummaryTiles facets={elementFacetsFor(config.declaredFilters)} />
    </Stack>
  )
}

/**
 * The screen which lists the registered elements of one kind of element,
 * composed like the screens of the registered services: the summary tiles
 * above the table, the title first columns of `elementListProps`, the aside
 * the caller composes from the shared details card and the recent changes,
 * and the create and edit dialog routes beside the list.
 */
const ElementList = ({ config, aside, ...props }: ElementListProps) => (
  <ListWithDialogs
    listGuesserProps={{
      ...props,
      ...elementListProps(config),
      header: <ElementHeader config={config} />,
      aside,
      additionalActions: elementRowActions(config),
    }}
  />
)

export default ElementList
