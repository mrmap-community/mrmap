import type { ReactNode } from 'react'
import {
  useRecordContext,
  type ButtonProps,
  type RaRecord,
} from 'react-admin'

import { useSelectedRecordContext } from '../../../../jsonapi/components/SelectedRecordContext'
import SelectedElementViewerCard from '../../Generic/ServiceShow/SelectedElementViewerCard'
import MapViewerButton from '../../WebMapService/Button/MapViewerButton'
import { type ElementListConfig } from './config'
import ElementList from './ElementList'
import ElementListAside from './ElementListAside'

/**
 * The attributes the list of layers answers, as the api names them in a
 * sparse fieldset.
 *
 * The states `is_active` and `is_broken` give the status column and the tiles
 * their answer, `hits` and `date_stamp` the last columns and `capabilities_url`
 * the per-layer document the viewer button of a row opens — the secured
 * capabilities of the layer itself, answered by
 * `registry/helper/resource_capabilities.py`, instead of the whole document of
 * the owning service. `identifier` is the name the client sends in its requests
 * for the layer, which the details panel shows next to the technical id.
 */
export const LAYER_LIST_FIELDS = [
  'id',
  'title',
  'abstract',
  'string_representation',
  'identifier',
  'hits',
  'date_stamp',
  'is_active',
  'is_broken',
  'capabilities_url',
  'service',
]

const LAYER_LIST_CONFIG: ElementListConfig = {
  resource: 'Layer',
  fields: LAYER_LIST_FIELDS,
  // the filters the LayerFilterSet of registry/filters/service.py declares for
  // the states of an element - the tiles and the facets only offer these
  declaredFilters: ['is_broken', 'is_active'],
  RowAction: LayerMapViewerButton,
}

/**
 * The button which opens one layer of the list in the map viewer.
 *
 * The layer is opened by its own capabilities document, which the api answers
 * per layer — so the viewer shows exactly the clicked layer and not the whole
 * service its user has to tick in the tree. The owning service is handed to
 * the button as the record of the tree it adds: the button asks the service
 * for its operations and activates the named layer the way the tree activates
 * a layer its user ticks. A row whose service is not answered cannot be
 * opened and says nothing instead.
 *
 * The layer is taken from the record context of the row, or from the record
 * the screen has selected when the button stands in the details panel.
 */
export function LayerMapViewerButton({
  record: namedRecord,
  size,
}: Readonly<{
  record?: RaRecord
  size?: ButtonProps['size']
}>): ReactNode {
  const contextRecord = useRecordContext()
  const { selectedRecord } = useSelectedRecordContext()
  const record = namedRecord ?? contextRecord ?? selectedRecord
  const serviceId = record?.service?.id as string | number | undefined
  const capabilitiesUrl = record?.capabilitiesUrl as string | undefined
  if (record === undefined || serviceId === undefined || capabilitiesUrl === undefined)
    return null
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

/**
 * The screen which lists the registered layers: the tiles above the table,
 * the details panel with the button which opens the selected layer in the
 * viewer above the recent changes, and the secured document of the owning
 * service below them — the way the screen of layers offered it before the
 * redesign. The same viewer button is a row action of the table.
 */
const ListLayer = () => (
  <ElementList
    config={LAYER_LIST_CONFIG}
    aside={
      <ElementListAside footer={<LayerMapViewerButton size="small" />}>
        <SelectedElementViewerCard />
      </ElementListAside>
    }
  />
)

export default ListLayer
