param name string
param location string
param serverFarmId string
param containerImage string
param containerPort int
param healthCheckPath string
param azdServiceName string
param appSettings array = []
param optionalAppSettings array = []
param corsAllowedOrigins array = []
param tags object = {}
param userAssignedIdentityResourceIds array = []

var siteAppSettings = concat(appSettings, optionalAppSettings, [
  {
    name: 'WEBSITES_PORT'
    value: string(containerPort)
  }
])

resource site 'Microsoft.Web/sites@2023-12-01' = {
  name: name
  location: location
  kind: 'app,linux,container'
  identity: empty(userAssignedIdentityResourceIds) ? {
    type: 'SystemAssigned'
  } : {
    type: 'SystemAssigned, UserAssigned'
    userAssignedIdentities: toObject(userAssignedIdentityResourceIds, id => id, id => {})
  }
  tags: union(tags, {
    'azd-service-name': azdServiceName
  })
  properties: {
    clientAffinityEnabled: false
    httpsOnly: true
    publicNetworkAccess: 'Enabled'
    serverFarmId: serverFarmId
    siteConfig: {
      acrUseManagedIdentityCreds: true
      alwaysOn: true
      // Variable-copy expansion reparses stringified JSON arrays as ARM expressions at CREATE.
      // Serialize directly in the resource property, without a variable-copy intermediate.
      appSettings: map(siteAppSettings, setting => {
        name: setting.name
        value: string(setting.value)
      })
      cors: {
        allowedOrigins: corsAllowedOrigins
        supportCredentials: false
      }
      ftpsState: 'Disabled'
      healthCheckPath: healthCheckPath
      http20Enabled: true
      linuxFxVersion: 'DOCKER|${containerImage}'
      minTlsVersion: '1.2'
      scmMinTlsVersion: '1.2'
      use32BitWorkerProcess: false
      webSocketsEnabled: false
    }
  }
}

output id string = site.id
output name string = site.name
output defaultHostName string = site.properties.defaultHostName
output principalId string = site.identity.principalId
