import type { ReactNode } from 'react'
import {
  RecordContextProvider,
  useResourceContext,
  useTranslate,
} from 'react-admin'

import { Chip, Stack, Typography } from '@mui/material'

import JsonApiReferenceField from '../../../../jsonapi/components/ReferenceField'
import { useSelectedRecordContext } from '../../../../jsonapi/components/SelectedRecordContext'
import SimpleCard from '../../../MUI/SimpleCard'
import {
  elementStatus,
  elementStatusColor,
  elementStatusLabel,
} from '../List/historyStatus'
import { type ElementListResource, SERVICE_OF_ELEMENT_RESOURCE } from './config'

/**
 * The details panel of the element a screen of elements has selected.
 *
 * The row a user clicked names the element; the card answers it the way the
 * details of the service lists answer a service: the human-readable title
 * first, then the identifier and the description, the owning service as a
 * link to its screen and the state of the element in the same words as the
 * rows and the recent changes. Without a click there is nothing to show, and
 * the card names the click which would answer it.
 *
 * The caller may hand the buttons which open the element in the viewer to the
 * `footer`, the way the aside of a service hands its buttons to its card.
 */
const ElementDetailsCard = ({ footer }: { footer?: ReactNode }) => {
  const { selectedRecord: record } = useSelectedRecordContext()
  const resource = useResourceContext()
  const translate = useTranslate()
  const serviceResource =
    SERVICE_OF_ELEMENT_RESOURCE[resource as ElementListResource]
  const keys = 'elementList.details'
  const status = elementStatus(record)

  const content =
    record === undefined ? (
      <Typography variant="body2" color="text.secondary">
        {translate(`${keys}.select`)}
      </Typography>
    ) : (
      <Stack spacing={1} sx={{ minWidth: 0 }}>
        <Stack
          direction="row"
          spacing={1}
          sx={{ alignItems: 'center', minWidth: 0 }}
        >
          <Typography
            variant="h6"
            sx={{ fontWeight: 600, overflowWrap: 'anywhere' }}
          >
            {record.title ?? record.stringRepresentation ?? record.id}
          </Typography>
          {status !== undefined ? (
            <Chip
              size="small"
              label={elementStatusLabel(status, translate)}
              color={elementStatusColor(status)}
              variant="outlined"
            />
          ) : null}
        </Stack>
        <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>
          {translate(`${keys}.id`, { id: String(record.id) })}
        </Typography>
        {record.abstract ? (
          <Typography
            variant="body2"
            color="text.secondary"
            sx={{ whiteSpace: 'pre-line', overflowWrap: 'anywhere' }}
          >
            {record.abstract}
          </Typography>
        ) : null}
        {serviceResource !== undefined ? (
          <RecordContextProvider value={record}>
            <JsonApiReferenceField
              source="service"
              reference={serviceResource}
              label={`${keys}.service`}
            />
          </RecordContextProvider>
        ) : null}
      </Stack>
    )

  return (
    <SimpleCard
      title={translate(`${keys}.title`)}
      cardProps={{ variant: 'outlined', sx: { width: '100%', height: 'auto' } }}
      footer={footer}
    >
      {content}
    </SimpleCard>
  )
}

export default ElementDetailsCard
