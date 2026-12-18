import type { DashboardPeriod } from '../dashboardStatistics';

import { Fragment, PropsWithChildren, useMemo } from 'react';
import {
  CreateButton,
  ListBase,
  SortPayload,
  useCanAccess,
  useResourceDefinition,
  WithListContext
} from 'react-admin';

import { Divider } from '@mui/material';

import { countOnlyRead, declaredListFilter } from '../useDashboardInventory';
import CardWithIcon from './CardWithIcon';
import ChangeLogList from './ChangeLogList';

export interface ResourceListCardProps extends PropsWithChildren {
    resource: string
    sort?: SortPayload
    withList?: boolean
    compact?: boolean
    /** the window of the dashboard header, which the trend of the card answers */
    period?: DashboardPeriod
}

/**
 * The card of one resource of the dashboard.
 *
 * The card which lists records (`withList`) *is* the list of its resource, so it
 * keeps the access gated list controller of react-admin: for a screen, the
 * answer of a denied `list` check is exactly the navigation react-admin performs
 * - to the access denied state.
 *
 * The card which only counts (`withList={false}`) is no screen, it is one number
 * read from the collection of the resource. Mounting the gated controller for it
 * let a single denied check navigate the whole application away, so every caller
 * without an administration role landed on the access denied state instead of the
 * dashboard (#1804). The count card therefore opts out of that controller's check
 * and answers a denied resource the way the other administrator cards of the
 * dashboard answer one: by not rendering at all. `canAccess` is the very check the
 * menu entry and the list of the resource are answered by, so the inventory never
 * advertises a screen its own navigation would refuse.
 */
const ResourceListCard = (
    {
        resource,
        sort,
        withList = true,
        compact = false,
        period,
        children
    }: ResourceListCardProps
) => {
  const { name, icon, hasCreate, options } = useResourceDefinition({ resource: resource })
  const { canAccess, isPending } = useCanAccess({ action: 'list', resource })
  // the number of the card is the number of the list of its resource: the params
  // of the shared count-only read of the screen (#1814), so tile, donut and the
  // charts name one number per kind and ask it once
  const count = useMemo(
      () => countOnlyRead(resource, declaredListFilter(options)),
      [resource, options]
  )

  // the count of a resource the caller may not list is never read and never
  // mounted - an absent card is the answer, not a navigation (#1804)
  if (!withList && (isPending || canAccess === false)) {
    return null
  }

  return (
      <ListBase
          resource={resource}
          filter={count.filter}
          sort={sort ?? count.sort}
          perPage={withList ? 100 : count.pagination.perPage}
          queryOptions={withList
            ? { meta: {} }
            : { ...count.queryOptions, meta: count.meta }}
          disableAuthentication={!withList}
          disableSyncWithLocation
      >
          <CardWithIcon
              to={`/${name}`}
              icon={icon}
              title={name}
              compact={compact}
              period={period}
              subtitle={
                  <WithListContext render={({ total }) => <Fragment>{total}</Fragment>} />
              }
          >
            {children}
            {!compact && hasCreate ?
                <Fragment><Divider /><CreateButton/></Fragment>: null
            }
            {!compact && <ChangeLogList/>}
          </CardWithIcon>
      </ListBase>
  );
};

export default ResourceListCard;
