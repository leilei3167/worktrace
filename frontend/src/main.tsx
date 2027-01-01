import { createRoot } from 'react-dom/client'
import './theme.css'
import Shell from './Shell'
import Overview from './Overview'

createRoot(document.getElementById('root')!).render(
  <Shell>{props=><Overview {...props}/>}</Shell>
)
