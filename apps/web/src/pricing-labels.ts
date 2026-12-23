/** Readable names for the codes prices are kept under. An unknown code is shown as it is. */

const DEPLOYMENT_TYPES: Record<string, string> = {
  GlobalStandard: 'Global Standard',
  DataZoneStandard: 'Data Zone Standard',
  Standard: 'Standard (regional)',
  GlobalBatch: 'Global Batch',
  DataZoneBatch: 'Data Zone Batch',
  GlobalProvisionedManaged: 'Global Provisioned',
  DataZoneProvisionedManaged: 'Data Zone Provisioned',
  ProvisionedManaged: 'Regional Provisioned',
  DeveloperTier: 'Developer',
  SelfHosted: 'Self-hosted',
}

export function typeLabel(value: string | null | undefined, empty = 'Any type') {
  if (!value) return empty
  return DEPLOYMENT_TYPES[value] ?? value
}

const REGIONS: Record<string, string> = {
  australiacentral: 'Australia Central', australiaeast: 'Australia East', australiasoutheast: 'Australia Southeast',
  austriaeast: 'Austria East', belgiumcentral: 'Belgium Central', brazilsouth: 'Brazil South',
  canadacentral: 'Canada Central', canadaeast: 'Canada East', centralindia: 'Central India', centralus: 'Central US',
  chilecentral: 'Chile Central', eastasia: 'East Asia', eastus: 'East US', eastus2: 'East US 2',
  francecentral: 'France Central', francesouth: 'France South', germanynorth: 'Germany North',
  germanywestcentral: 'Germany West Central', indonesiacentral: 'Indonesia Central', israelcentral: 'Israel Central',
  italynorth: 'Italy North', japaneast: 'Japan East', japanwest: 'Japan West', koreacentral: 'Korea Central',
  koreasouth: 'Korea South', malaysiawest: 'Malaysia West', mexicocentral: 'Mexico Central',
  newzealandnorth: 'New Zealand North', northcentralus: 'North Central US', northeurope: 'North Europe',
  norwayeast: 'Norway East', norwaywest: 'Norway West', polandcentral: 'Poland Central', qatarcentral: 'Qatar Central',
  southafricanorth: 'South Africa North', southafricawest: 'South Africa West', southcentralus: 'South Central US',
  southeastasia: 'Southeast Asia', southindia: 'South India', spaincentral: 'Spain Central',
  swedencentral: 'Sweden Central', swedensouth: 'Sweden South', switzerlandnorth: 'Switzerland North',
  switzerlandwest: 'Switzerland West', uaecentral: 'UAE Central', uaenorth: 'UAE North', uksouth: 'UK South',
  ukwest: 'UK West', usgovarizona: 'US Gov Arizona', usgovtexas: 'US Gov Texas', usgovvirginia: 'US Gov Virginia',
  westcentralus: 'West Central US', westeurope: 'West Europe', westindia: 'West India', westus: 'West US',
  westus2: 'West US 2', westus3: 'West US 3',
}

export const regionLabel = (value: string) => REGIONS[value] ?? value
