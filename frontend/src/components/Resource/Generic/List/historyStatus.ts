import type { ChipProps } from '@mui/material'

import type { RaRecord, useTranslate } from 'react-admin'

/** the translate function of react-admin, without a runtime import */
type Translate = ReturnType<typeof useTranslate>

/**
 * The human readable state of a record of the registry.
 *
 * One answer for the rows of the element lists and their details panel, so the
 * same record never reads healthy in one panel and broken in the other:
 *
 * - an element which is not stored as active is inactive, whatever else it
 *   carries, because nothing of it is served and searched;
 * - a broken element answers itself;
 * - a record which answers neither attribute — a feature type, which has no
 *   such state — stays undefined and is shown without a state.
 *
 * The attributes are read as the api answers them, which camelizes its field
 * names (settings.py `JSON_API_FORMAT_FIELD_NAMES`): `isActive` by everything
 * derived from `CommonServiceInfo`, `isBroken` by everything derived from
 * `AbstractMetadata`.
 */
export type ElementStatus = 'active' | 'broken' | 'inactive'

/** the state of a record, or undefined when it answers none of the states */
export const elementStatus = (
  record?: RaRecord,
): ElementStatus | undefined => {
  if (!record) return undefined
  if (record.isActive === false) return 'inactive'
  if (record.isBroken === true) return 'broken'
  if (record.isActive === true) return 'active'
  return undefined
}

/** the label of the state of an element, in the words of the catalogs */
export const elementStatusLabel = (
  status: ElementStatus,
  translate: Translate,
): string => translate(`elementList.status.${status}`)

/** the color the chip of the state of an element is shown with */
export const elementStatusColor = (status: ElementStatus): ChipProps['color'] => {
  switch (status) {
    case 'inactive':
      return 'warning'
    case 'broken':
      return 'error'
    case 'active':
      return 'success'
  }
}
