export interface CardSourceRef {
  source: string
  id: number | string
}

export interface WorkCard {
  id: number | string
  source?: string
  date?: string
  start_time?: string
  end_time?: string
  time_point?: string
  time_range?: string
  is_cross_day?: boolean
  is_manual?: boolean
  title?: string
  category?: string
  project?: string
  summary?: string
  key_outputs?: unknown
  source_refs?: unknown
  generated_by?: string
  created_at?: string
}

export interface CardsResponse {
  date?: string
  count?: number
  llm_configured?: boolean
  cards?: WorkCard[]
}

export interface CreateCardPayload {
  date: string
  time: string
  title: string
  project: string
  category: string
  summary: string
  key_outputs: string[]
}

export interface CreateCardResponse {
  ok?: boolean
  id?: number | string
  card?: WorkCard
}

export interface GenerateCardsResponse {
  ok?: boolean
  cards_created?: number
  message?: string
  error?: string
}

export interface ExtractNowResponse {
  ok?: boolean
  cards_created?: number
  cards_updated?: number
  message?: string
  error?: string
}

export interface DetailResponse {
  ok?: boolean
  item?: Record<string, unknown>
}
