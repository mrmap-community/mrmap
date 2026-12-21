import ElementList from './ElementList'

export const FEATURE_TYPE_LIST_FIELDS = [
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

const ListFeatureType = () => <ElementList config={{ resource: 'FeatureType' }} />

export default ListFeatureType
