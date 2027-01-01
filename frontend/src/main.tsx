import { lazy, Suspense, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './theme.css'
import Shell, { type View } from './Shell'
import Overview from './Overview'
import Settings, { Onboarding } from './settings'

const Timeline = lazy(() => import('./timeline'))
const Reports = lazy(() => import('./reports'))
const Library = lazy(() => import('./library'))

function CurrentPage(props: View) {
  switch (props.page) {
    case 'overview':
      return <Overview {...props} />
    case 'timeline':
      return <Timeline {...props} />
    case 'reports':
      return <Reports {...props} />
    case 'settings':
      return <Settings {...props} />
    default:
      return <Library {...props} page={props.page} />
  }
}

function Workspace(props: View) {
  const [configRevision, setRevision] = useState(0)
  return (
    <>
      <Onboarding onSaved={() => setRevision((n) => n + 1)} />
      <Suspense fallback={<p role="status">正在打开页面…</p>}>
        <CurrentPage {...props} refresh={props.refresh + configRevision} />
      </Suspense>
    </>
  )
}

createRoot(document.getElementById('root')!).render(<Shell>{(props) => <Workspace {...props} />}</Shell>)
