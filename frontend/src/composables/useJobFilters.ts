import { onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import type { Job } from '@/api/hr'
import { jobDirectory, type JobDirectory } from '@/api/recruiting'

export function useJobFilters(onError:(error:Error)=>void) {
  const jobs=ref<Job[]>([])
  const departments=ref<JobDirectory['filter_departments']>([])
  let timer:ReturnType<typeof setInterval>|undefined
  let pending=false
  let stopped=false

  async function refresh(reportError=false) {
    if (pending || document.hidden) return
    pending=true
    try {
      const directory=await jobDirectory()
      if (stopped) return
      const ids=new Set(directory.filter_job_ids)
      jobs.value=directory.items.filter(job=>ids.has(job.id))
      departments.value=directory.filter_departments
    } catch (error) {
      if (reportError && !stopped) onError(error as Error)
    } finally {
      pending=false
    }
  }

  function start() {
    if (timer!==undefined) return
    stopped=false
    void refresh(true)
    timer=setInterval(()=>void refresh(),30000)
  }
  function stop() {
    stopped=true
    clearInterval(timer)
    timer=undefined
  }
  onMounted(start)
  onActivated(start)
  onDeactivated(stop)
  onBeforeUnmount(stop)
  return {jobs,departments}
}
