import type { ReactNode } from 'react'
import {
  CanAccess,
  useGetRecordRepresentation,
  useResourceContext,
  useTranslate,
} from 'react-admin'

import { Stack } from '@mui/material'

import { useSelectedRecordContext } from '../../../../jsonapi/components/SelectedRecordContext'
import useOperation from '../../../../jsonapi/hooks/useOperation'
import SimpleCard from '../../../MUI/SimpleCard'
import HistoryList from '../History/HistoryList'
import ElementDetailsCard from './ElementDetailsCard'

/**
 * The aside of a screen which lists the registered elements of one service.
 *
 * The card of the element which is selected comes first, because a screen of
 * elements is navigated by looking at one element after another: its identity
 * and its state are answered above the changelog, and the buttons the caller
 * hands to the card — the way to the map viewer — stand below the identity.
 * The changelog is asked for the selected element when there is one and for
 * all elements of the resource when there is none, which its subheader names.
 * The changelog card appears when the api answers events for the resource at
 * all; otherwise the details card is the whole aside.
 */
const ElementListAside = ({
  children,
}: {
  /** further cards shown below the changelog, as the viewer of the service */
  children?: ReactNode
}) => {
  const resource = useResourceContext()
  const historyResource = `Historical${resource}`
  const historyOperation = useOperation(`list_${historyResource}`)
  const { selectedRecord } = useSelectedRecordContext()
  const getRecordRepresentation = useGetRecordRepresentation(resource)
  const translate = useTranslate()

  return (
    <Stack
      spacing={2}
      sx={{
        ml: { xs: 0, md: 2 },
        mt: { xs: 2, md: 0 },
        width: { xs: '100%', md: 360, xl: 440 },
        minWidth: 0,
        flexShrink: 0,
        alignSelf: 'flex-start',
      }}
    >
      <ElementDetailsCard />
      {historyOperation && resource && (
        <CanAccess action="list" resource={historyResource}>
          <SimpleCard
            headerProps={{ sx: { flexShrink: 0 } }}
            contentProps={{
              sx: {
                p: 0,
                minHeight: 0,
                overflowY: 'auto',
                '&:last-child': { pb: 0 },
              },
            }}
            cardProps={{
              variant: 'outlined',
              sx: {
                width: '100%',
                maxHeight: 360,
                display: 'flex',
                flexDirection: 'column',
                overflow: 'hidden',
              },
            }}
            title={translate('historyList.title')}
            subheader={
              selectedRecord
                ? translate('historyList.selectedElement', {
                    element:
                      selectedRecord.title ||
                      getRecordRepresentation(selectedRecord),
                  })
                : translate('historyList.allElements')
            }
          >
            {/* the events of the changelog belong to one element, so a new
                selection asks for the events of the element it names and not for
                the events of the element before it */}
            <HistoryList
              key={selectedRecord?.id ?? 'all'}
              variant="compact"
              resource={historyResource}
              related={resource}
            />
          </SimpleCard>
        </CanAccess>
      )}
      {children}
    </Stack>
  )
}

export default ElementListAside
