import ElementList from './ElementList'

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

const ListLayer = () => <ElementList config={{ resource: 'Layer' }} />

export default ListLayer
