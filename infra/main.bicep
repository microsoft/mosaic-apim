targetScope = 'resourceGroup'

@description('The azd environment name.')
param environmentName string

@description('The default Azure region for resources. App Service hosting can be overridden separately.')
param location string = 'eastus2'

@description('The region for only the App Service plan and API, web and portal sites. Defaults to location.')
param appServiceLocation string = location

@description('The App Service Plan SKU.')
param appServicePlanSku string = 'B1'

@description('The API Management SKU in Name_Capacity format.')
param apimSkuName string = 'Developer_1'

@description('Opt in to creating a co-located API Management gateway. By default, deploy MOSAIC only and register existing gateways afterward.')
param deployApim bool = false

@description('Optional existing bootstrap gateway resource ID when deployApim is false. Leave empty to deploy without a gateway. No permissions or diagnostics are written to an existing gateway here.')
param externalBootstrapApimResourceId string = ''

@description('Additional tags for newly owned resources.')
param additionalTags object = {}

@description('Reviewed existing tag values to preserve only on Cosmos and the backend/management vaults. Any approved exception expiry must be supplied unchanged; this template never creates or renews an expiry.')
param coreBackingResourceTags object = {}

@description('Publisher name for an explicitly requested API Management deployment.')
param apimPublisherName string = ''

@description('Publisher email for an explicitly requested API Management deployment.')
param apimPublisherEmail string = ''

@description('The Entra tenant identifier. Required; the azd preprovision hook sets it.')
param tenantId string = ''

@description('The MOSAIC API application (client) ID. Required; the azd preprovision hook sets it.')
param apiAppClientId string = ''

@description('Optional GUID audience of the separate model-runtime API. Must differ from the MOSAIC control-plane API client ID.')
param modelRuntimeClientId string = ''

@description('Optional GUID of the public client people sign in with to get delegated model-runtime tokens. Must differ from the API and model-runtime client IDs.')
param modelClientId string = ''

@description('Whether Entra bootstrap should configure group claims for MOSAIC audiences.')
param entraGroupClaims string = 'true'

@description('The MOSAIC API service principal object ID. Required; the azd preprovision hook sets it.')
param apiServicePrincipalObjectId string = ''

@description('The MOSAIC SPA application (client) ID. Required; the azd preprovision hook sets it.')
param spaAppClientId string = ''

@description('The MOSAIC portal application (client) ID. Required; the azd preprovision hook sets it.')
param portalAppClientId string = ''

@description('The exposed application ID URI for the MOSAIC API. Required; the azd preprovision hook sets it.')
param apiApplicationIdUri string = ''

@description('The delegated scope exposed by the MOSAIC API. Required; the azd preprovision hook sets it.')
param apiScope string = ''

@description('Allowed development origins for browser-based access.')
param localhostOrigins array = [
  'http://localhost:3000'
  'http://localhost:5173'
]

@description('The API health check path.')
param apiHealthCheckPath string = '/readyz'

@description('Read timeout in seconds for MCP discovery, including scale-to-zero cold starts.')
@minValue(1)
@maxValue(120)
param mcpDiscoveryTimeoutSeconds int = 20

@description('The web health check path.')
param webHealthCheckPath string = '/healthz'

@description('Placeholder image used before azd deploy publishes the API container image.')
param apiPlaceholderImage string = 'mcr.microsoft.com/azuredocs/aci-helloworld:latest'

@description('Placeholder image used before azd deploy publishes the web container image.')
param webPlaceholderImage string = 'mcr.microsoft.com/appsvc/staticsite:latest'

@description('Placeholder image used before azd deploy publishes the portal container image.')
param portalPlaceholderImage string = 'mcr.microsoft.com/appsvc/staticsite:latest'

@description('The API container port.')
param apiContainerPort int = 8000

@description('The web container port.')
param webContainerPort int = 8080

@description('The portal container port.')
param portalContainerPort int = 8080

@description('JSON array of exact approved Teams Workflows hostnames. Empty disables shared destinations.')
param teamsWorkflowAllowedHosts string = '[]'

@allowed([
  'disabled'
  'managedIdentity'
  'clientSecret'
])
@description('Optional private Teams bot OAuth source. Does not create a bot or enable notifications.')
param teamsBotAuthMode string = 'disabled'

@description('Optional client ID of the single-tenant bot app or its user-assigned managed identity.')
param teamsBotAppId string = ''

@description('Optional HTTPS Key Vault secret reference for bot client-credential OAuth, never the credential.')
@secure()
param teamsBotSecretReference string = ''

@description('Existing user-assigned bot identity to attach to the API host for managedIdentity OAuth.')
param teamsBotManagedIdentityResourceId string = ''

@description('Optional application ID URI the API asks Entra for a token for to read AWS or Google billing data without a stored key. Creates no app registration.')
param billingFederationAudience string = ''

@description('Optional application ID URI the API asks Entra for a token for to sign in to an AWS role, to renew a Bedrock API key or read AWS model lists. Creates no app registration.')
param awsFederationAudience string = ''

// `azd up` resolves parameters before it runs the preprovision hook, and prompts for any without a
// default. The hook sets these values, so they default to empty and are checked here instead.
var missingIdentityHint = 'is empty: the azd preprovision hook did not set it. Run "azd hooks run preprovision", then "azd provision". Without azd, pass the value yourself.'
var requiredTenantId = empty(tenantId) ? fail('tenantId ${missingIdentityHint}') : tenantId
var requiredApiAppClientId = empty(apiAppClientId) ? fail('apiAppClientId ${missingIdentityHint}') : apiAppClientId
var requiredApiServicePrincipalObjectId = empty(apiServicePrincipalObjectId) ? fail('apiServicePrincipalObjectId ${missingIdentityHint}') : apiServicePrincipalObjectId
var requiredSpaAppClientId = empty(spaAppClientId) ? fail('spaAppClientId ${missingIdentityHint}') : spaAppClientId
var requiredPortalAppClientId = empty(portalAppClientId) ? fail('portalAppClientId ${missingIdentityHint}') : portalAppClientId
var requiredApiApplicationIdUri = empty(apiApplicationIdUri) ? fail('apiApplicationIdUri ${missingIdentityHint}') : apiApplicationIdUri
var requiredApiScope = empty(apiScope) ? fail('apiScope ${missingIdentityHint}') : apiScope

var normalizedEnv = toLower(replace(replace(environmentName, '_', '-'), '.', '-'))
var envLabel = startsWith(normalizedEnv, 'mosaic-') ? substring(normalizedEnv, 7) : normalizedEnv
var envToken = toLower(replace(envLabel, '-', ''))
var suffix = substring(uniqueString(subscription().subscriptionId, resourceGroup().id, normalizedEnv), 0, 6)
var sharedTags = union({
  'azd-env-name': environmentName
  'managed-by': 'azd'
  'mosaic-environment': environmentName
  product: 'MOSAIC'
}, additionalTags)
var backingResourceTags = union(sharedTags, coreBackingResourceTags)
var planName = take('asp-mosaic-${envLabel}-${suffix}', 40)
var acrName = toLower(take('mosaic${envToken}${suffix}acr', 50))
var apiWebAppName = take('mosaic-${envLabel}-api-${suffix}', 60)
var webWebAppName = take('mosaic-${envLabel}-web-${suffix}', 60)
var portalWebAppName = take('mosaic-${envLabel}-portal-${suffix}', 60)
var cosmosName = take('cosmos-mosaic-${envLabel}-${suffix}', 44)
var keyVaultName = toLower(take('kvmosaic${envToken}${suffix}', 24))
var managementKeyVaultName = toLower(take('kvmgmt${envToken}${suffix}', 24))
var logAnalyticsName = take('log-mosaic-${envLabel}-${suffix}', 63)
var appInsightsName = take('appi-mosaic-${envLabel}-${suffix}', 260)
var apimName = take('apim-mosaic-${envLabel}-${suffix}', 50)
var bootstrapApimParts = split(externalBootstrapApimResourceId, '/')
var bootstrapApimName = deployApim ? apimName : (empty(externalBootstrapApimResourceId) ? '' : last(bootstrapApimParts))
var bootstrapApimSubscriptionId = deployApim || empty(externalBootstrapApimResourceId) ? subscription().subscriptionId : bootstrapApimParts[2]
var bootstrapApimResourceGroup = deployApim || empty(externalBootstrapApimResourceId) ? resourceGroup().name : bootstrapApimParts[4]
var apimSkuParts = split(apimSkuName, '_')
var apimSkuTier = apimSkuParts[0]
var apimSkuCapacity = int(apimSkuParts[1])
var apiUrl = 'https://${apiWebAppName}.azurewebsites.net'
var webUrl = 'https://${webWebAppName}.azurewebsites.net'
var portalUrl = 'https://${portalWebAppName}.azurewebsites.net'
var apimGatewayUrl = empty(bootstrapApimName) ? '' : 'https://${bootstrapApimName}.azure-api.net'
var authorityUrl = uri(environment().authentication.loginEndpoint, requiredTenantId)
// Where MOSAIC queries gateway logs for usage. Each sovereign cloud has its own query endpoint.
var logAnalyticsQueryEndpoints = {
  AzureChinaCloud: 'https://api.loganalytics.azure.cn'
  AzureUSGovernment: 'https://api.loganalytics.us'
}
var logAnalyticsQueryEndpoint = logAnalyticsQueryEndpoints[?environment().name] ?? 'https://api.loganalytics.azure.com'
var apiCorsAllowedOrigins = concat(localhostOrigins, [
  webUrl
  portalUrl
])
var apiAppSettings = [
  {
    name: 'MOSAIC_MCP_DISCOVERY_TIMEOUT_SECONDS'
    value: string(mcpDiscoveryTimeoutSeconds)
  }
  {
    name: 'MOSAIC_TEAMS_WORKFLOW_ALLOWED_HOSTS'
    value: json(teamsWorkflowAllowedHosts)
  }
  {
    name: 'MOSAIC_TEAMS_BOT_AUTH_MODE'
    value: teamsBotAuthMode
  }
  {
    name: 'MOSAIC_TEAMS_BOT_APP_ID'
    value: teamsBotAppId
  }
  {
    name: 'MOSAIC_TEAMS_BOT_SECRET_REFERENCE'
    value: teamsBotSecretReference
  }
  {
    name: 'MOSAIC_ENVIRONMENT'
    value: 'azure'
  }
  {
    name: 'MOSAIC_AUTH_MODE'
    value: 'entra'
  }
  {
    name: 'MOSAIC_REPOSITORY_BACKEND'
    value: 'cosmos'
  }
  {
    name: 'MOSAIC_AUTHORITY_URL'
    value: authorityUrl
  }
  {
    name: 'MOSAIC_TENANT_ID'
    value: requiredTenantId
  }
  {
    name: 'MOSAIC_API_CLIENT_ID'
    value: requiredApiAppClientId
  }
  {
    name: 'MOSAIC_MODEL_RUNTIME_CLIENT_ID'
    value: modelRuntimeClientId
  }
  {
    name: 'MOSAIC_MODEL_CLIENT_ID'
    value: modelClientId
  }
  {
    name: 'MOSAIC_ENTRA_GROUP_CLAIMS'
    value: entraGroupClaims
  }
  {
    name: 'MOSAIC_SPA_CLIENT_ID'
    value: requiredSpaAppClientId
  }
  {
    name: 'MOSAIC_API_APPLICATION_ID_URI'
    value: requiredApiApplicationIdUri
  }
  {
    name: 'MOSAIC_API_SCOPE'
    value: requiredApiScope
  }
  {
    name: 'MOSAIC_FRONTEND_URL'
    value: webUrl
  }
  {
    name: 'MOSAIC_PORTAL_URL'
    value: portalUrl
  }
  {
    name: 'MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON'
    value: 'true'
  }
  {
    name: 'MOSAIC_APIM_GATEWAY_URL'
    value: apimGatewayUrl
  }
  {
    name: 'MOSAIC_COSMOS_ENDPOINT'
    value: cosmos.outputs.endpoint
  }
  {
    name: 'MOSAIC_KEY_VAULT_URI'
    value: keyVault.outputs.vaultUri
  }
  {
    name: 'MOSAIC_KEY_VAULT_RESOURCE_ID'
    value: keyVault.outputs.id
  }
  {
    name: 'MOSAIC_MANAGEMENT_KEY_VAULT_URI'
    value: managementKeyVault.outputs.vaultUri
  }
  {
    name: 'MOSAIC_CORS_ORIGINS'
    value: apiCorsAllowedOrigins
  }
  {
    name: 'MOSAIC_APPLICATIONINSIGHTS_CONNECTION_STRING'
    value: monitoring.outputs.connectionString
  }
  {
    name: 'MOSAIC_APIM_SUBSCRIPTION_ID'
    value: bootstrapApimSubscriptionId
  }
  {
    name: 'MOSAIC_APIM_RESOURCE_GROUP'
    value: bootstrapApimResourceGroup
  }
  {
    name: 'MOSAIC_APIM_SERVICE_NAME'
    value: bootstrapApimName
  }
  {
    name: 'MOSAIC_COSMOS_OBSERVED_STATE_CONTAINER'
    value: 'observed-state'
  }
  {
    name: 'MOSAIC_COSMOS_USAGE_ROLLUPS_CONTAINER'
    value: 'usage-rollups'
  }
  {
    name: 'MOSAIC_USAGE_SOURCE'
    value: 'rollups'
  }
  {
    name: 'MOSAIC_LOG_ANALYTICS_ENDPOINT'
    value: logAnalyticsQueryEndpoint
  }
]
var webAppSettings = [
  {
    name: 'MOSAIC_API_BASE_URL'
    value: apiUrl
  }
  {
    name: 'MOSAIC_PORTAL_URL'
    value: portalUrl
  }
  {
    name: 'MOSAIC_ENTRA_TENANT_ID'
    value: requiredTenantId
  }
  {
    name: 'MOSAIC_ENTRA_CLIENT_ID'
    value: requiredSpaAppClientId
  }
  {
    name: 'MOSAIC_ENTRA_API_SCOPE'
    value: requiredApiScope
  }
  {
    name: 'MOSAIC_APPLICATIONINSIGHTS_CONNECTION_STRING'
    value: monitoring.outputs.connectionString
  }
]
var portalAppSettings = [
  {
    name: 'MOSAIC_API_BASE_URL'
    value: apiUrl
  }
  {
    name: 'MOSAIC_ENTRA_TENANT_ID'
    value: requiredTenantId
  }
  {
    name: 'MOSAIC_ENTRA_CLIENT_ID'
    value: requiredPortalAppClientId
  }
  {
    name: 'MOSAIC_ENTRA_API_SCOPE'
    value: requiredApiScope
  }
  {
    name: 'MOSAIC_APPLICATIONINSIGHTS_CONNECTION_STRING'
    value: monitoring.outputs.connectionString
  }
]

module monitoring './modules/monitoring.bicep' = {
  name: 'monitoring'
  params: {
    location: location
    tags: sharedTags
    workspaceName: logAnalyticsName
    appInsightsName: appInsightsName
  }
}

module acr './modules/container-registry.bicep' = {
  name: 'containerRegistry'
  params: {
    location: location
    name: acrName
    tags: sharedTags
  }
}

module plan './modules/app-service-plan.bicep' = {
  name: 'appServicePlan'
  params: {
    location: appServiceLocation
    name: planName
    skuName: appServicePlanSku
    tags: sharedTags
  }
}

module cosmos './modules/cosmosdb.bicep' = {
  name: 'cosmos'
  params: {
    location: location
    name: cosmosName
    tags: backingResourceTags
  }
}

module keyVault './modules/key-vault.bicep' = {
  name: 'keyVault'
  params: {
    location: location
    name: keyVaultName
    tags: backingResourceTags
    tenantId: requiredTenantId
  }
}

module managementKeyVault './modules/key-vault.bicep' = {
  name: 'managementKeyVault'
  params: {
    location: location
    name: managementKeyVaultName
    tags: backingResourceTags
    tenantId: requiredTenantId
  }
}

module apiApp './modules/web-app.bicep' = {
  name: 'apiApp'
  params: {
    appSettings: apiAppSettings
    // Added only when they're set, so a deployment that doesn't use them keeps the settings it has.
    optionalAppSettings: filter([
      {
        name: 'MOSAIC_BILLING_FEDERATION_AUDIENCE'
        value: billingFederationAudience
      }
      {
        name: 'MOSAIC_AWS_FEDERATION_AUDIENCE'
        value: awsFederationAudience
      }
    ], setting => !empty(setting.value))
    userAssignedIdentityResourceIds: teamsBotAuthMode == 'managedIdentity' && !empty(teamsBotManagedIdentityResourceId) ? [teamsBotManagedIdentityResourceId] : []
    azdServiceName: 'api'
    containerImage: apiPlaceholderImage
    containerPort: apiContainerPort
    corsAllowedOrigins: apiCorsAllowedOrigins
    healthCheckPath: apiHealthCheckPath
    location: appServiceLocation
    name: apiWebAppName
    serverFarmId: plan.outputs.id
    tags: sharedTags
  }
}

module webApp './modules/web-app.bicep' = {
  name: 'webApp'
  params: {
    appSettings: webAppSettings
    azdServiceName: 'web'
    containerImage: webPlaceholderImage
    containerPort: webContainerPort
    corsAllowedOrigins: []
    healthCheckPath: webHealthCheckPath
    location: appServiceLocation
    name: webWebAppName
    serverFarmId: plan.outputs.id
    tags: sharedTags
  }
}

module portalApp './modules/web-app.bicep' = {
  name: 'portalApp'
  params: {
    appSettings: portalAppSettings
    azdServiceName: 'portal'
    containerImage: portalPlaceholderImage
    containerPort: portalContainerPort
    corsAllowedOrigins: []
    healthCheckPath: webHealthCheckPath
    location: appServiceLocation
    name: portalWebAppName
    serverFarmId: plan.outputs.id
    tags: sharedTags
  }
}

module apim './modules/apim.bicep' = if (deployApim) {
  name: 'apim'
  params: {
    appInsightsConnectionString: monitoring.outputs.connectionString
    appInsightsResourceId: monitoring.outputs.appInsightsId
    location: location
    name: apimName
    publisherEmail: apimPublisherEmail
    publisherName: apimPublisherName
    skuCapacity: apimSkuCapacity
    skuName: apimSkuTier
    tags: sharedTags
  }
}

resource acrResource 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: acrName
}

resource apiSiteResource 'Microsoft.Web/sites@2023-12-01' existing = {
  name: apiWebAppName
}

resource webSiteResource 'Microsoft.Web/sites@2023-12-01' existing = {
  name: webWebAppName
}

resource portalSiteResource 'Microsoft.Web/sites@2023-12-01' existing = {
  name: portalWebAppName
}

resource cosmosAccount 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' existing = {
  name: cosmosName
}

resource keyVaultResource 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

resource logAnalyticsResource 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: logAnalyticsName
}

resource appInsightsResource 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource apimResource 'Microsoft.ApiManagement/service@2022-08-01' existing = {
  name: apimName
}

resource apiAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acrName, apiWebAppName, 'AcrPull')
  scope: acrResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
  dependsOn: [
    acr
  ]
}

resource webAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acrName, webWebAppName, 'AcrPull')
  scope: acrResource
  properties: {
    principalId: webApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
  dependsOn: [
    acr
  ]
}

resource portalAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acrName, portalWebAppName, 'AcrPull')
  scope: acrResource
  properties: {
    principalId: portalApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
  dependsOn: [
    acr
  ]
}

resource apiKeyVaultSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVaultName, apiWebAppName, 'KeyVaultSecretsUser')
  scope: keyVaultResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    keyVault
  ]
}

// An endpoint MOSAIC reaches with an API key keeps that key in Key Vault, and API Management reads
// it there itself, through a Key Vault-backed named value, with its system-assigned identity. See
// ADR 0018. MOSAIC stores only the secret's identifier.
resource apimKeyVaultSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployApim) {
  name: guid(keyVaultName, apimName, 'KeyVaultSecretsUser')
  scope: keyVaultResource
  properties: {
    principalId: apim!.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    keyVault
  ]
}

// Reader on the vault lets MOSAIC read its role assignments and network rules, so it can check
// which gateways can read a key stored there. It grants no access to any secret.
resource apiKeyVaultReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVaultName, apiWebAppName, 'Reader')
  scope: keyVaultResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'acdd72a7-3385-48ef-bd42-f606fba81ae7')
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    keyVault
  ]
}

// An administrator who can't store a resource's API key in Key Vault can give it to MOSAIC, which
// writes it into this vault as a secret, writes a new version when the key is replaced, and deletes
// the secret when the endpoint is removed. See ADR 0021. The secret-write role is scoped to this
// one vault, and Key Vault Secrets User above stays for reading.
resource apiKeyVaultSecretsOfficer 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVaultName, apiWebAppName, 'KeyVaultSecretsOfficer')
  scope: keyVaultResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7')
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    keyVault
  ]
}

resource managementKeyVaultResource 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: managementKeyVaultName
}

// APIM's backend-secret read role must never cover management credentials.
resource apiManagementVaultSecretsOfficer 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(managementKeyVaultName, apiWebAppName, 'KeyVaultSecretsOfficer')
  scope: managementKeyVaultResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7')
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    managementKeyVault
  ]
}

// Publishing a model creates APIs, backends, policy fragments, products and subscriptions in this
// service, so read access is no longer sufficient. See ADR 0010, which also records that this
// built-in role carries subscriptions/listSecrets and that MOSAIC never calls it.
resource apiApimContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployApim) {
  name: guid(apimName, apiWebAppName, 'ApiManagementServiceContributor')
  scope: apimResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '312a565d-c81f-4fd8-895a-4e21e48d571c')
  }
  dependsOn: [
    apim
  ]
}

resource apiLogAnalyticsReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(logAnalyticsName, apiWebAppName, 'LogAnalyticsReader')
  scope: logAnalyticsResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '73c42c96-874c-492b-b04d-ab87d138a893')
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    monitoring
  ]
}

resource apiMonitoringReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appInsightsName, apiWebAppName, 'MonitoringReader')
  scope: appInsightsResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '43d0d8ad-25c7-4714-9337-8ba259a9fe05')
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    monitoring
  ]
}

// Usage comes from the gateway's own logs, queried in the context of the API Management service,
// which needs read access to the service's logs and diagnostic settings. See ADR 0019.
resource apiApimMonitoringReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployApim) {
  name: guid(apimName, apiWebAppName, 'MonitoringReader')
  scope: apimResource
  properties: {
    principalId: apiApp.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '43d0d8ad-25c7-4714-9337-8ba259a9fe05')
  }
  dependsOn: [
    apim
  ]
}

resource cosmosDataContributor 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  name: guid(cosmosName, apiWebAppName, 'SqlDataContributor')
  parent: cosmosAccount
  properties: {
    principalId: apiApp.outputs.principalId
    roleDefinitionId: '${cosmosAccount.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    scope: cosmosAccount.id
  }
  dependsOn: [
    #disable-next-line no-unnecessary-dependson
    cosmos
  ]
}

resource acrDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: acrResource
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    acr
  ]
}

resource cosmosDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: cosmosAccount
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    cosmos
  ]
}

resource keyVaultDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: keyVaultResource
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'audit'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    keyVault
  ]
}

resource apimDiagnosticsSettings 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (deployApim) {
  name: 'to-log-analytics'
  scope: apimResource
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    apim
  ]
}

resource managementKeyVaultDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: managementKeyVaultResource
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'audit'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    managementKeyVault
  ]
}

resource apiSiteDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: apiSiteResource
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    apiApp
  ]
}

resource webSiteDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: webSiteResource
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    webApp
  ]
}

resource portalSiteDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: portalSiteResource
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    workspaceId: monitoring.outputs.workspaceId
  }
  dependsOn: [
    portalApp
  ]
}

output API_APP_NAME string = apiApp.outputs.name
output API_APP_URL string = apiUrl
output API_APP_PRINCIPAL_ID string = apiApp.outputs.principalId
output WEB_APP_NAME string = webApp.outputs.name
output WEB_APP_URL string = webUrl
output WEB_APP_PRINCIPAL_ID string = webApp.outputs.principalId
output PORTAL_APP_NAME string = portalApp.outputs.name
output PORTAL_APP_URL string = portalUrl
output PORTAL_APP_PRINCIPAL_ID string = portalApp.outputs.principalId
output APIM_NAME string = bootstrapApimName
output APIM_GATEWAY_URL string = apimGatewayUrl
output APIM_RESOURCE_ID string = deployApim ? apim!.outputs.id : externalBootstrapApimResourceId
output APIM_PRINCIPAL_ID string = deployApim ? apim!.outputs.principalId : ''
output API_APP_RESOURCE_ID string = apiSiteResource.id
output WEB_APP_RESOURCE_ID string = webSiteResource.id
output PORTAL_APP_RESOURCE_ID string = portalSiteResource.id
output MANAGEMENT_KEY_VAULT_NAME string = managementKeyVault.outputs.name
output MANAGEMENT_KEY_VAULT_RESOURCE_ID string = managementKeyVault.outputs.id
output MANAGEMENT_KEY_VAULT_URI string = managementKeyVault.outputs.vaultUri
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = acr.outputs.loginServer
output AZURE_CONTAINER_REGISTRY_NAME string = acr.outputs.name
output AZURE_CONTAINER_REGISTRY_RESOURCE_ID string = acrResource.id
output COSMOSDB_ACCOUNT_NAME string = cosmos.outputs.name
output COSMOSDB_ENDPOINT string = cosmos.outputs.endpoint
output KEY_VAULT_NAME string = keyVault.outputs.name
output KEY_VAULT_URI string = keyVault.outputs.vaultUri
output KEY_VAULT_RESOURCE_ID string = keyVault.outputs.id
output LOG_ANALYTICS_WORKSPACE_NAME string = monitoring.outputs.workspaceName
output LOG_ANALYTICS_WORKSPACE_ID string = monitoring.outputs.workspaceId
output APPLICATION_INSIGHTS_NAME string = monitoring.outputs.appInsightsName
output APPLICATION_INSIGHTS_RESOURCE_ID string = monitoring.outputs.appInsightsId
output APPLICATION_INSIGHTS_CONNECTION_STRING string = monitoring.outputs.connectionString
output MOSAIC_TENANT_ID string = requiredTenantId
output MOSAIC_API_CLIENT_ID string = requiredApiAppClientId
output MOSAIC_MODEL_RUNTIME_CLIENT_ID string = modelRuntimeClientId
output MOSAIC_MODEL_CLIENT_ID string = modelClientId
output MOSAIC_API_SCOPE string = requiredApiScope
output MOSAIC_SPA_CLIENT_ID string = requiredSpaAppClientId
output MOSAIC_PORTAL_CLIENT_ID string = requiredPortalAppClientId
output MOSAIC_API_SERVICE_PRINCIPAL_OBJECT_ID string = requiredApiServicePrincipalObjectId
