import type { Platform } from './compte'

export type LinkType = 'direct' | 'landing'

export const LINK_TYPES: LinkType[] = ['direct', 'landing']

export interface TrackedLink {
  id: string
  domain_id: string | null
  slug: string
  link_type: LinkType
  destination: string
  plateforme: Platform
  persona_id: string | null
  compte_id: string | null
  active: boolean
  group_name: string | null
  created_at: string
  updated_at: string
}

export interface LinkInput {
  domain_id: string | null
  slug: string
  link_type: LinkType
  destination: string
  plateforme: Platform
  persona_id: string | null
  compte_id: string | null
  active: boolean
  group_name: string | null
}

export interface LinkFilters {
  domain_id?: string
  plateforme?: Platform
  active?: boolean
}

export interface Domain {
  id: string
  host: string
  max_active_links: number
  alert_threshold: number
  created_at: string
  updated_at: string
}

export interface DomainInput {
  host: string
  max_active_links: number
  alert_threshold: number
}

export interface ClickEvent {
  id: string
  link_id: string
  clicked_at: string
  country: string
  city: string
  device: string
  browser: string
  referrer: string | null
}

export interface LinkStats {
  clicks_total: number
  clicks_7d: number
  clicks_today: number
  unique_countries: number
}

// Worker analytics (from Scale Links Worker)
export interface WorkerAnalytics {
  total: number
  unique: number
  cta: number
  cvr: number
  bots: number
  leads: number
  conversions: number
  revenue: number
  by_day: Record<string, { clicks: number; unique: number; bots: number; cta: number; cvr: number }>
  by_button: Record<string, { clicks: number; label: string; type: string; cvr: number }>
}

export interface WorkerLead {
  id: string
  ip: string
  country: string
  device: string
  status: string
  first_click_ts: number
  last_click_ts: number
  click_count: number
  first_domain: string
  last_domain: string
  first_slug: string
  last_slug: string
  platform: string
  persona_id: string
  revenue: number
  converted_at: string
}

export interface LPBlock {
  ty: 'btn' | 'tile' | 'half'
  t: string
  s?: string
  url: string
  img?: string
  ic?: string
  pri?: boolean
  escape: 'none' | 'on_tap' | 'on_load'
  protection: 'none' | 'safe_page' | 'redirect' | 'captcha'
  is_adult: boolean
  redirect_url?: string
}
