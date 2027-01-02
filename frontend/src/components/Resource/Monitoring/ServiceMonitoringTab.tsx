import { useMemo, useState, type ComponentType } from 'react';
import { ResourceContext, useCanAccess, useRecordContext, useResourceContext, useTranslate } from 'react-admin';

import { Button, Stack } from '@mui/material';

import { RelatedResource } from '../../../providers/dataProvider';
import { getSetupConfig } from './monitoringSetupConfig';
import SetupMonitoringDialog from './SetupMonitoringDialog';

export interface ServiceMonitoringTabProps {
  /** resource of the monitoring setting of the shown service */
  settingResource: string;
  /** component which lists the settings of the shown service */
  ListComponent: ComponentType<{ relatedResource?: Partial<RelatedResource> }>;
}

/** Tab which lists the monitoring settings of the shown service. */
export const ServiceMonitoringTab = ({
  settingResource,
  ListComponent
}: ServiceMonitoringTabProps) => {
  const resource = useResourceContext()
  const record = useRecordContext()
  const translate = useTranslate()
  const [setupOpen, setSetupOpen] = useState(false)

  const config = getSetupConfig(settingResource)
  const { canAccess: mayCreateSetting } = useCanAccess({
    action: 'create',
    resource: settingResource,
  })
  const { canAccess: mayCreateCapabilities } = useCanAccess({
    action: 'create',
    resource: config?.capabilitiesProbe.resource ?? settingResource,
  })
  const { canAccess: mayCreateOperation } = useCanAccess({
    action: 'create',
    resource: config?.operationProbe.resource ?? settingResource,
  })
  const maySetUp =
    config !== undefined &&
    mayCreateSetting &&
    mayCreateCapabilities &&
    mayCreateOperation

  const relatedResource = useMemo<RelatedResource | undefined>(() => {
    if (resource !== undefined && record !== undefined) {
      return { resource, id: record.id }
    }
  }, [resource, record])

  return (
    <ResourceContext value={settingResource}>
      {maySetUp && relatedResource?.id !== undefined && (
        <Stack direction="row" sx={{ mb: 1, justifyContent: "flex-end" }}>
          <Button variant="outlined" onClick={() => setSetupOpen(true)}>
            {translate('monitoringSetup.button')}
          </Button>
        </Stack>
      )}
      <ListComponent relatedResource={relatedResource} />
      {setupOpen && relatedResource?.id !== undefined && (
        <SetupMonitoringDialog
          settingResource={settingResource}
          serviceId={String(relatedResource.id)}
          onClose={() => setSetupOpen(false)}
        />
      )}
    </ResourceContext>
  )
}

export default ServiceMonitoringTab
