import SelectedElementViewerCard from '../../Generic/ServiceShow/SelectedElementViewerCard'
import { type ElementListConfig } from './config'
import ElementList from './ElementList'
import ElementListAside from './ElementListAside'

/**
 * The attributes the list of feature types answers, as the api names them in
 * a sparse fieldset — the columns of the table and the details panel.
 *
 * The per-resource capabilities url is answered by the api already
 * (`registry/helper/resource_capabilities.py`), but the viewer of a single
 * feature type is gated on the viewer issues for the web feature services;
 * until those answer, the aside opens the owning service instead, the way the
 * screen of feature types always did. `identifier` is the name a client sends
 * in its GetFeature for the type, which the details panel shows beside the
 * technical id.
 */
export const FEATURE_TYPE_LIST_FIELDS = [
  'id',
  'title',
  'abstract',
  'string_representation',
  'identifier',
  'hits',
  'date_stamp',
  'service',
]

const FEATURE_TYPE_LIST_CONFIG: ElementListConfig = {
  resource: 'FeatureType',
  fields: FEATURE_TYPE_LIST_FIELDS,
  // FeatureTypeFilterSet of registry/filters/service.py declares no filter for
  // the states of an element, so the screen counts its elements without
  // offering facets it could not filter by
  declaredFilters: [],
}

/**
 * The screen which lists the registered feature types: the tiles above the
 * table, the details panel above the recent changes and, below them, the
 * buttons which open the owning service in the viewer with the selected
 * feature type activated — the way the screen of feature types always opened
 * the viewer until the per-feature-type viewer answers.
 */
const ListFeatureType = () => (
  <ElementList
    config={FEATURE_TYPE_LIST_CONFIG}
    aside={
      <ElementListAside>
        <SelectedElementViewerCard />
      </ElementListAside>
    }
  />
)

export default ListFeatureType
