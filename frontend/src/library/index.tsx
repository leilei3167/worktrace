import type { PageProps } from '../shared'
import AiPage from './AiPage'
import ImPage from './ImPage'
import RecordsPage from './RecordsPage'
import './library.css'

export interface LibraryProps extends PageProps {
  page: 'records' | 'ai' | 'im'
  query: string
}

export default function Library(props: LibraryProps) {
  if (props.page === 'records') {
    return <RecordsPage {...props} />
  }
  if (props.page === 'ai') {
    return <AiPage {...props} />
  }
  return <ImPage {...props} />
}
