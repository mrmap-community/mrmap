import type { ReactNode } from 'react'
import {
  RecordContextProvider,
  useGetOne,
  useResourceContext,
  useTranslate,
  type RaRecord,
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
import CopyValueButton from '../RecordShow/CopyValueButton'
import { type ElementListResource, SERVICE_OF_ELEMENT_RESOURCE } from './config'
import {
  RELATIONS_OF_ELEMENT,
  coverageBoundsOf,
  coverageLabel,
  referenceSystemsOf,
  relatedName,
  relatedRecords,
} from './elementDetails'

/** A value of the element which is stated by the api, with its reason to read. */
const Detail = ({ label, children }: { label: string; children: ReactNode }) => (
  <Stack spacing={0.25} sx={{ minWidth: 0 }}>
    <Typography variant="overline" color="text.secondary">
      {label}
    </Typography>
    {children}
  </Stack>
)

/** The names of the related records of one relationship, as chips which wrap. */
const Chips = ({ items }: { items: string[] }) => (
  <Stack direction="row" useFlexGap sx={{ flexWrap: 'wrap', gap: 0.5 }}>
    {items.map((item) => (
      <Chip key={item} size="small" variant="outlined" label={item} />
    ))}
  </Stack>
)

/** A value which is copied as a whole — the technical ones users hand around. */
const CopyableValue = ({
  text,
  value,
  tooltipKey,
}: {
  text: string
  value: string
  tooltipKey: string
}) => (
  <Stack
    direction="row"
    spacing={0.5}
    sx={{ alignItems: 'center', minWidth: 0 }}
  >
    <Typography variant="body2" sx={{ minWidth: 0, overflowWrap: 'anywhere' }}>
      {text}
    </Typography>
    <CopyValueButton value={value} tooltipKey={tooltipKey} />
  </Stack>
)

/** The title the list answered for the element, with the state it is in. */
const Identity = ({ record }: { record: RaRecord }) => {
  const translate = useTranslate()
  const status = elementStatus(record)

  return (
    <Stack direction="row" spacing={1} sx={{ alignItems: 'center', minWidth: 0 }}>
      <Typography variant="h6" sx={{ fontWeight: 600, overflowWrap: 'anywhere' }}>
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
  )
}

/** The technical values a reader hands a client, each of them copied whole. */
const TechnicalValues = ({ record }: { record: RaRecord }) => {
  const translate = useTranslate()
  const keys = 'elementList.details'

  return (
    <>
      <CopyableValue
        text={translate(`${keys}.id`, { id: String(record.id) })}
        value={String(record.id)}
        tooltipKey="recordShow.copyId"
      />
      {record.identifier ? (
        <CopyableValue
          text={translate(`${keys}.identifier`, {
            identifier: String(record.identifier),
          })}
          value={String(record.identifier)}
          tooltipKey="recordShow.copyIdentifier"
        />
      ) : null}
      {record.abstract ? (
        <Typography
          variant="body2"
          color="text.secondary"
          sx={{ whiteSpace: 'pre-line', overflowWrap: 'anywhere' }}
        >
          {record.abstract}
        </Typography>
      ) : null}
    </>
  )
}

/**
 * The described values of the relations the api answered. A value appears only
 * when the element has it — an element without a coverage does not ask a
 * reader about an extent it does not have.
 */
const DescribedValues = ({
  relations,
  isLayer,
}: {
  relations?: RaRecord
  isLayer: boolean
}) => {
  const translate = useTranslate()
  const keys = 'elementList.details'
  if (relations === undefined) return null

  const keywords = relatedRecords(relations.keywords).map(relatedName)
  const referenceSystems = referenceSystemsOf(relations, isLayer).map(
    relatedName,
  )
  const bounds = coverageBoundsOf(relations)

  return (
    <>
      {keywords.length > 0 ? (
        <Detail label={translate(`${keys}.keywords`)}>
          <Chips items={keywords} />
        </Detail>
      ) : null}
      {referenceSystems.length > 0 ? (
        <Detail label={translate(`${keys}.referenceSystems`)}>
          <Chips items={referenceSystems} />
        </Detail>
      ) : null}
      {bounds !== undefined ? (
        <Detail label={translate(`${keys}.bbox`)}>
          <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>
            {coverageLabel(bounds)}
          </Typography>
        </Detail>
      ) : null}
    </>
  )
}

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
 * A row is answered by the sparse fieldset of the list, which keeps the
 * relations out; the keywords, the reference systems and the coverage are
 * asked for with the selection, for the one element which is shown. The parts
 * of the answer describe themselves and leave out what the element does not
 * have. The two technical values are copied from the panel, which is where a
 * user reaches for them.
 *
 * The caller may hand the buttons which open the element in the viewer to the
 * `footer`, the way the aside of a service hands its buttons to its card.
 */
const ElementDetailsCard = ({ footer }: { footer?: ReactNode }) => {
  const { selectedRecord: record } = useSelectedRecordContext()
  const resource = useResourceContext() as ElementListResource
  const translate = useTranslate()
  const serviceResource =
    SERVICE_OF_ELEMENT_RESOURCE[resource as ElementListResource]
  const keys = 'elementList.details'

  // the relations which describe the element are not part of the sparse
  // fieldset of the rows, so the panel asks for them for this element only
  const { data: relations } = useGetOne(
    resource,
    {
      id: record?.id as string,
      meta: {
        jsonApiParams: { include: RELATIONS_OF_ELEMENT[resource] },
      },
    },
    { enabled: record !== undefined },
  )

  const content =
    record === undefined ? (
      <Typography variant="body2" color="text.secondary">
        {translate(`${keys}.select`)}
      </Typography>
    ) : (
      <Stack spacing={1} sx={{ minWidth: 0 }}>
        <Identity record={record} />
        <TechnicalValues record={record} />
        {serviceResource !== undefined ? (
          <RecordContextProvider value={record}>
            <JsonApiReferenceField
              source="service"
              reference={serviceResource}
              label={`${keys}.service`}
            />
          </RecordContextProvider>
        ) : null}
        <DescribedValues relations={relations} isLayer={resource === 'Layer'} />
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
