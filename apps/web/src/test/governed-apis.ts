import type {
  Gateway, GovernedApi, ObservedApi, ObservedApimUser, ObservedProduct, ObservedSubscription,
} from '../types'

export function buildGateway(overrides: Partial<Gateway> = {}): Gateway {
  return {
    id: 'gateway_1',
    tenantId: 'tenant-test',
    name: 'Production gateway',
    provider: 'apim',
    azureResourceId:
      '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test' +
      '/providers/Microsoft.ApiManagement/service/apim-test',
    subscriptionId: '00000000-0000-0000-0000-000000000000',
    resourceGroup: 'rg-test',
    serviceName: 'apim-test',
    environment: 'production',
    managementMode: 'observe',
    status: 'connected',
    access: {
      canRead: true,
      canWrite: false,
      evaluation: 'effectivePermissions',
      checkedAt: '2026-12-01T12:00:00Z',
      missingActions: [],
      remediation: null,
      message: 'MOSAIC can read this gateway.',
    },
    capabilities: {
      skuName: 'Developer',
      skuCapacity: 1,
      provisioningState: 'Succeeded',
      location: 'eastus2',
      gatewayUrl: 'https://apim-test.example.test',
      managementApiVersion: '2024-05-01',
      aiGatewayPolicies: 'available',
      mcpServers: 'available',
      identityObserved: true,
      notes: [],
    },
    inventory: {
      apis: 2,
      aiApis: 0,
      mcpServers: 0,
      operations: 2,
      products: 1,
      subscriptions: 1,
      users: 1,
      groups: 0,
      backends: 0,
      namedValues: 0,
      policyDocuments: 0,
      policyFragments: 0,
      recognizedFacets: 0,
      unrecognizedFacets: 0,
      mosaicManagedFacets: 0,
    },
    lastSyncedAt: '2026-12-01T12:05:00Z',
    lastSyncError: null,
    createdAt: '2026-12-01T11:00:00Z',
    updatedAt: '2026-12-01T12:05:00Z',
    ...overrides,
  }
}

export function buildApi(overrides: Partial<GovernedApi> = {}): GovernedApi {
  return {
    id: 'api_orders',
    tenantId: 'tenant-test',
    gatewayId: 'gateway_1',
    apiName: 'orders-api',
    displayName: 'Orders API',
    path: 'orders',
    serviceUrl: 'https://orders.example.test',
    protocols: ['https'],
    apiType: 'http',
    apiRevision: '1',
    apiVersion: null,
    subscriptionRequired: true,
    operationCount: 2,
    productNames: [],
    visibility: 'catalog',
    summary: 'Look up customer orders.',
    owningTeam: 'Order fulfilment',
    contactUrl: 'mailto:orders@example.test',
    adoptedAt: '2026-12-02T09:00:00Z',
    adoptedBy: 'admin-object-id',
    createdAt: '2026-12-02T09:00:00Z',
    updatedAt: '2026-12-02T09:00:00Z',
    ...overrides,
  }
}

export function buildSighting(overrides: Partial<ObservedApi> = {}): ObservedApi {
  return {
    id: 'observed_orders',
    name: 'orders-api',
    displayName: 'Orders API',
    path: 'orders',
    protocols: ['https'],
    serviceUrl: 'https://orders.example.test',
    isCurrent: true,
    subscriptionRequired: true,
    aiKind: 'none',
    aiSignals: [],
    operationCount: 2,
    productNames: [],
    ...overrides,
  }
}

export function buildProduct(overrides: Partial<ObservedProduct> = {}): ObservedProduct {
  return {
    id: 'product_partners',
    name: 'partners',
    displayName: 'Partner APIs',
    state: 'published',
    subscriptionRequired: true,
    approvalRequired: false,
    apiNames: ['orders-api'],
    ...overrides,
  }
}

export function buildSubscription(overrides: Partial<ObservedSubscription> = {}): ObservedSubscription {
  return {
    id: 'subscription_1',
    name: 'subscription-1',
    displayName: 'Shop front',
    scope: '',
    scopeKind: 'api',
    scopeName: 'orders-api',
    state: 'active',
    ownerLabel: null,
    ...overrides,
  }
}

export function buildUser(overrides: Partial<ObservedApimUser> = {}): ObservedApimUser {
  return {
    id: 'user_diego',
    name: 'diego',
    displayName: 'Diego Siciliani',
    email: 'diego@example.test',
    identityProviders: [],
    groupNames: [],
    ...overrides,
  }
}
