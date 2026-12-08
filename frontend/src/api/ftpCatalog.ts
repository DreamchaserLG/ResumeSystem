import { api, ApiError } from './client'

export interface CatalogFolder {
  path: string
  parent_path: string | null
  department_id: number | null
  job_id: number | null
  writable: boolean
  /** 名单类顶层目录（含入职/年份，如「2026入职」）：简历归档展示，不算部门/岗位。 */
  roster?: boolean
  archive_level?: 'root' | 'year' | 'month' | null
}

export interface ArchiveFile { filename:string; size:number }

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

export async function fetchCatalog(): Promise<FtpCatalog> {
  try {
    return await api.get<FtpCatalog>('/job-catalog')
  } catch (error) {
    if (error instanceof ApiError && error.status===404) return {enabled:false,synced_at:null,folders:[]}
    throw error
  }
}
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

const archiveQuery = (folder:string) => new URLSearchParams({folder}).toString()
export const ensureArchiveFolder = (year:number, month:number) =>
  api.post<{path:string}>('/job-catalog/archives/folders', {year, month})
export const fetchArchiveFiles = (folder:string) =>
  api.get<{items:ArchiveFile[]}>('/job-catalog/archives/files?' + archiveQuery(folder))
export const uploadArchiveResume = (folder:string, body:FormData) =>
  api.upload<ArchiveFile>('/job-catalog/archives/uploads?' + archiveQuery(folder),body)
