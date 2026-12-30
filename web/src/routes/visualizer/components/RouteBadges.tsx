import { routeColor, routeInk } from '../lib/colors'
import styles from './RouteBadges.module.css'

export default function RouteBadges({ routes }: { routes: string[] }) {
  return <span className={styles.routes}>{routes.map(route =>
    <span key={route} className={styles.route} style={{ background: routeColor(route), color: routeInk(route) }}>{route}</span>
  )}</span>
}
