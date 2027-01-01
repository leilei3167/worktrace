import { lazy, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import './theme.css'
import Shell, { type View } from './Shell'
import Overview from './Overview'
import Settings, { Onboarding } from './settings'

const Timeline = lazy(()=>import('./timeline'))
const Reports = lazy(()=>import('./reports'))
const Library = lazy(()=>import('./library'))

function CurrentPage(props: View) {
  switch(props.page){
    case 'overview': return <Overview {...props}/>
    case 'timeline': return <Timeline {...props}/>
    case 'reports': return <Reports {...props}/>
    case 'settings': return <Settings {...props}/>
    default: return <Library {...props} page={props.page}/>
  }
}

createRoot(document.getElementById('root')!).render(
  <Shell>{props=><>
    <Onboarding/>
    <Suspense fallback={<p role="status">正在打开页面…</p>}><CurrentPage {...props}/></Suspense>
  </>}</Shell>
)
