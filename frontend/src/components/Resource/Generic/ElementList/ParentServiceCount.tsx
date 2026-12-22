import { useDataProvider, useTranslate } from 'react-admin'

import ErrorIcon from '@mui/icons-material/Error'
import { CircularProgress, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'

import {
  type ElementListResource,
  type MrMapDataProvider,
} from '../../../../providers/dataProvider'

const ParentServiceCount = ({
  resource,
  filter,
}: {
  resource: ElementListResource
  filter: Record<string, unknown>
}) => {
  const dataProvider = useDataProvider() as MrMapDataProvider
  const translate = useTranslate()
  const { data, error, isPending } = useQuery({
    queryKey: ['element-parent-service-count', resource, filter],
    queryFn: () => dataProvider.countParentServices(resource, filter),
    refetchInterval: 60000,
    retry: false,
  })

  if (isPending) return <CircularProgress size={14} />
  if (error) {
    return (
      <ErrorIcon
        color="error"
        fontSize="small"
        titleAccess={translate('elementList.tiles.countUnavailable')}
      />
    )
  }
  return (
    <Typography component="span" variant="h5">
      {data}
    </Typography>
  )
}

export default ParentServiceCount
