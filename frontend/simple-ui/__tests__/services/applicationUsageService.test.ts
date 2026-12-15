import apiClient from '../../src/services/api';
import {
  fetchApplicationUsageList,
  fetchApplicationUsageSummary,
} from '../../src/services/applicationUsageService';

jest.mock('../../src/services/api', () => ({
  __esModule: true,
  default: { get: jest.fn() },
}));

const get = apiClient.get as jest.Mock;

const sentParams = (): Record<string, unknown> => get.mock.calls[0][1].params;

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue({ data: {} });
});

describe('tenant_id on the applications APIs', () => {
  it('sends "all" for every institution, which the API requires', async () => {
    await fetchApplicationUsageSummary(null);
    expect(sentParams()).toEqual({ tenant_id: 'all' });

    get.mockClear();
    await fetchApplicationUsageList({ tenantId: '  ', limit: 5 });
    expect(sentParams()).toMatchObject({ tenant_id: 'all', limit: 5 });
  });

  it("sends one institution's ID, trimmed", async () => {
    await fetchApplicationUsageSummary(' 42 ');
    expect(sentParams()).toEqual({ tenant_id: '42' });

    get.mockClear();
    await fetchApplicationUsageList({ tenantId: '42', search: ' clinic ', show: 'all', sortBy: 'requests', sortOrder: 'desc' });
    expect(sentParams()).toEqual({ tenant_id: '42', search: 'clinic', sortBy: 'requests', sortOrder: 'desc' });
  });
});
