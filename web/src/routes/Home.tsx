import { Link } from 'react-router-dom'
import styles from './Home.module.css'

export default function Home() {
  return (
    <main className={styles.page}>
      <header className={styles.header}><span>Subway Challenge</span><nav style={{display: 'flex', gap: 16}}><Link to="/visualizer">Station explorer ↗</Link><Link to="/solver">Solver ↗</Link></nav></header>
      <section className={styles.hero}>
        <p className={styles.eyebrow}>New York City · A transit experiment</p>
        <h1>Every station.<br />One journey.</h1>
        <p className={styles.description}>Exploring the hidden structure of the subway, from the platforms beneath our feet to the connections that make a journey possible.</p>
        <Link className={styles.button} to="/visualizer">Explore the stations <span aria-hidden="true">↗</span></Link>
      </section>
      <footer className={styles.footer}>An independent research project · Station reconstructions are provisional.</footer>
    </main>
  )
}
