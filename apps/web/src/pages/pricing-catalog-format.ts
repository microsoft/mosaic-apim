export const today = () => new Date().toISOString().slice(0, 10)

export function dateLabel(value: string) {
  return new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric' })
    .format(new Date(value.length === 10 ? `${value}T00:00:00Z` : value))
}

export const timeLabel = (value: string) =>
  new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))

export const cloudName = (cloud: string | null) =>
  cloud === 'commercial' ? 'Azure Commercial' : cloud === 'government' ? 'Azure Government' : cloud ?? 'Unknown cloud'
