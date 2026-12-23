import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { type TagPlace, tagsOn } from '../tags'
import styles from './Tags.module.css'

/**
 * The tags on one cost center, model or MCP server. They're all managed on the Tags page.
 * `governed` is false for something MOSAIC imported, whose gateway policy it doesn't write.
 */
export function PlaceTags({ place, governed = true }: { place: TagPlace; governed?: boolean }) {
  const api = useMosaicApi()
  const settings = useQuery({ queryKey: ['tags'], queryFn: () => api.getTags() })
  if (!settings.data) return <>{settings.isError ? 'Unavailable' : 'Loading…'}</>
  const tags = tagsOn(settings.data, place, governed)
  return <>
    {tags.length === 0 ? 'None · ' : <span className={styles.pills}>
      {tags.map((tag) => <span key={tag.key} className={styles.pill}>
        <span>{tag.label}</span>{tag.value ?? 'from the sign-in token'}
      </span>)}
    </span>}
    <Link to="/cost-centers?tab=tags" className={styles.manage}>Manage tags</Link>
  </>
}
