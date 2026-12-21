import axios from 'axios';
import { afterEach, expect, it, vi } from 'vitest';

import { axiosDefaultsFor } from './HttpClientContext';

afterEach(() => {
  document.cookie = 'csrftoken=; Max-Age=0; Path=/';
  vi.restoreAllMocks();
});

it('sends the CSRF cookie as a header only to the configured API origin', async () => {
  const api = new URL(window.location.origin);
  api.port = '8001';
  const client = axios.create(axiosDefaultsFor(api.origin));
  document.cookie = 'csrftoken=organization-test; Path=/';

  const header = vi.spyOn(XMLHttpRequest.prototype, 'setRequestHeader');
  vi.spyOn(XMLHttpRequest.prototype, 'send').mockImplementation(() => {
    throw new Error('request captured');
  });

  await expect(client.post('/api/accounts/organizations')).rejects.toThrow('request captured');
  expect(header).toHaveBeenCalledWith('X-CSRFToken', 'organization-test');

  header.mockClear();
  await expect(client.post('https://other.example/api')).rejects.toThrow('request captured');
  expect(header).not.toHaveBeenCalledWith('X-CSRFToken', 'organization-test');
});
