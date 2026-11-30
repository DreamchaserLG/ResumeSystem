import { api } from './client'

export interface CatalogFolder {
  path: string
  department_id: number | null
  job_id: number | null
  writable: boolean
}

export interface FtpCatalog {
  enabled: boolean
  synced_at: string | null
  folders: CatalogFolder[]
}

export type SyncStatus =
  | { status: 'pending' | 'running' | 'busy' }
  | { status: 'failed'; message: string }
  | { status: 'complete'; folders: number; added: number; updated: number; deleted: number;
      unchanged: number; skipped: number; queued?: number; message?: string }

export const fetchCatalog = () => api.get<FtpCatalog>('/job-catalog')
export interface CatalogJobDetails {
  jd: string; requirements: string; required_skills: string[]; experience_tags: string[]
  recruitment_type: string; planned_headcount: number | null; target_date: string | null; source_category: string
}

export const createCatalogFolder = (parent: string, name: string, department_id: number | null, details?: CatalogJobDetails) =>
  api.post<{path: string; job_id: number | null}>('/job-catalog/folders', {parent, name, department_id, details})
export const createCatalogDepartment = (name: string) =>
  api.post<{path: string; department_id: number; job_id: null}>('/job-catalog/departments', {name})
export const startCatalogSync = () => api.post<{id: string}>('/job-catalog/sync')
export const fetchSync = (id: string) => api.get<SyncStatus>('/job-catalog/sync/' + id)
