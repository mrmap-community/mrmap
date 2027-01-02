import type { ReactNode } from 'react'
import {
  useRecordContext,
  useResourceContext,
  type ButtonProps,
  type RaRecord,
} from 'react-admin'

import { useSelectedRecordContext } from '../../../../jsonapi/components/SelectedRecordContext'
import WfsMapViewerButton from '../../WebFeatureService/Button/MapViewerButton'
import MapViewerButton from '../../WebMapService/Button/MapViewerButton'

const ElementMapViewerButton = ({
  record: namedRecord,
  size,
}: Readonly<{
  record?: RaRecord
  size?: ButtonProps['size']
}>): ReactNode => {
  const resource = useResourceContext()
  const contextRecord = useRecordContext()
  const { selectedRecord } = useSelectedRecordContext()
  const record = namedRecord ?? contextRecord ?? selectedRecord
  const serviceId = record?.service?.id as string | number | undefined
  const capabilitiesUrl = record?.capabilitiesUrl as string | undefined
  if (record === undefined || serviceId === undefined || capabilitiesUrl === undefined)
    return null
  if (resource === 'FeatureType') return (
    <WfsMapViewerButton
      wfsRecord={{ id: serviceId }}
      capabilititesUrl={capabilitiesUrl}
      element={record}
      size={size}
    />
  )
  return (
    <MapViewerButton
      wmsRecord={{ id: serviceId }}
      capabilititesUrl={capabilitiesUrl}
      element={record}
      protocol="WMS"
      size={size}
    />
  )
}

export default ElementMapViewerButton
