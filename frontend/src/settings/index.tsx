import './settings.css'
import type { PageProps } from '../shared'
import SettingsPage from './SettingsPage'

export { Onboarding } from './Onboarding'

export default function Settings(props: PageProps) {
  return <SettingsPage {...props} />
}
