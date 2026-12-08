// The rendered half of the #1912 guard: what the browser actually resolves.
// The static half — no source below src/ may name a public image without its
// leading slash — is the #1912 block of ../../vite.config.spec.mjs, where the
// whole-tree scan lives beside the `base: '/'` check of #941. Together they keep
// `/mrmap_openapi_loading_*.png` and `/mr_map.png` at the origin root: a name
// without the slash is relative, so the browser resolved it against the
// directory of the route and the asset rule of docker/nginx/mrmap.conf answered
// a real 404 — which the beacon of #942 then reported as
// `/api/system/error?source=resource&msg=IMG failed to load: …`, four times per
// deep entry, for what was a pure rendering defect.

import { ReadyState } from 'react-use-websocket';

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { HttpClientContext, HttpClientStatus } from '../context/HttpClientContext';
import Logo from './Layout/Logo';
import EmptyList from './Lists/Empty';
import EmptyListWithFilter from './Lists/EmptyWithFilter';
import LoadingOpenApi from './Loading/LoadingOpenApi';

// A deep entry is all the failure needs. Resolution is asserted against this
// fixed url and never against the jsdom base, and its last segment carries no
// dot, so a relative name resolves into the *route directory* — the observed
// failure: /BackgroundProcess/77687/mrmap_openapi_loading_01.png.
const DEEP_ROUTE = 'http://mrmap.test/BackgroundProcess/77687/show';

// the images of frontend/public/ these four components render; vite.config.spec
// asserts this list against the directory itself
const PUBLIC_IMAGES = [
  'mr_map.png',
  'mr_map_500.png',
  'mr_map_empty_list.png',
  'mr_map_empty_list_with_filter.png',
  'mrmap_openapi_loading_01.png',
  'mrmap_openapi_loading_02.png',
  'mrmap_openapi_loading_03.png',
  'mrmap_openapi_loading_05.png',
  'mrmap_openapi_loading_06.png',
];

// the two empty states read the resource definition and render the react-admin
// empty widgets; their content is their own concern, only their image is here
vi.mock('react-admin', () => ({
  CreateButton: () => null,
  ListNoResults: () => null,
  useResourceDefinition: () => ({ hasCreate: false, name: 'WebMapService' }),
  useTranslate: () => (key: string) => key,
}));

const renderSplash = (status: HttpClientStatus) => render(
  <HttpClientContext.Provider
    value={{
      api: undefined,
      error: undefined,
      init: () => undefined,
      isPending: false,
      realtimeIsReady: ReadyState.CONNECTING,
      setRealtimeIsReady: () => undefined,
      status,
    }}
  >
    <LoadingOpenApi canComplete={false} />
  </HttpClientContext.Provider>,
);

// A root-absolute src resolves to the origin root from every route; a relative
// one drifts by the depth of the route, which is exactly the defect.
const expectAtOriginRoot = (src: string | null, expected: string) => {
  expect(src, `the image url of ${expected} is set`).not.toBeNull();
  const resolved = new URL(src as string, DEEP_ROUTE);
  expect(resolved.origin, `${src} stays on the origin`).toBe('http://mrmap.test');
  expect(resolved.pathname, `${src} resolves at the origin root`).toBe(`/${expected}`);
  expect(PUBLIC_IMAGES, `${src} is one of the images of public/`).toContain(expected);
};

const renderedImage = () => {
  const images = screen.getAllByRole('img');
  expect(images.length, 'exactly one image renders').toBe(1);
  return images[0];
};

describe('public images on a deep route (#1912)', () => {
  it('renders the header logo at the origin root', () => {
    render(<Logo />);
    expectAtOriginRoot(renderedImage().getAttribute('src'), 'mr_map.png');
  });

  it('renders the empty list illustration at the origin root', () => {
    render(<EmptyList />);
    expectAtOriginRoot(renderedImage().getAttribute('src'), 'mr_map_empty_list.png');
  });

  it('renders the filtered empty list illustration at the origin root', () => {
    render(<EmptyListWithFilter />);
    expectAtOriginRoot(renderedImage().getAttribute('src'), 'mr_map_empty_list_with_filter.png');
  });

  it('renders every splash frame at the origin root', () => {
    const frames: string[] = [];
    for (const status of Object.values(HttpClientStatus)) {
      const { unmount } = renderSplash(status);
      const frame = renderedImage().getAttribute('src');
      expect(frame, `status ${status} renders a frame`).not.toBeNull();
      expectAtOriginRoot(frame, (frame as string).replace(/^\//, ''));
      frames.push(frame as string);
      unmount();
    }
    // the statuses of the boot sequence each draw their own frame
    expect(new Set(frames).size).toBe(Object.values(HttpClientStatus).length);
  });
});
