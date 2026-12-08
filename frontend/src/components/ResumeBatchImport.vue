<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { CloudUploadOutline } from '@vicons/ionicons5'
import { ElButton, ElDialog, ElSelect, ElOption, ElProgress, ElTag } from 'element-plus'
import { api } from '@/api/client'
import type { ImportedResume, Job } from '@/api/hr'
import type { JobDirectory } from '@/api/recruiting'
import { fetchCatalog, uploadArchiveResume, type CatalogFolder } from '@/api/ftpCatalog'
import FilePickerZone from './FilePickerZone.vue'
type State = 'ready'|'sending'|'parsing'|'published'|'stored'|'archived'|'failed'|'unsupported'
type BatchItem = {key:string; file:File; path:string; state:State; message?:string; id?:number;ftpJob?:number}
const props=defineProps<{modelValue:boolean; mode:'single'|'batch'; jobs:Job[];
  departments?:JobDirectory['filter_departments']; preferredJob?:number; archivePath?:string}>()
const emit=defineEmits<{
  'update:modelValue':[value:boolean]; updated:[job:number]; uploading:[value:boolean]
  imported:[job:number,resumes:ImportedResume[]]; 'select-resume':[job:number,id:number]
  archived:[folder:string]
}>()
const job=ref<number>()
const department=ref<number>()
const ftpJobs=ref(new Map<number,CatalogFolder>())
const ftpLoading=ref(false)
const ftpReady=ref(false)
const items=ref<BatchItem[]>([])
const active=ref(false)
const folder=ref<HTMLInputElement>()
const files=ref<HTMLInputElement>()
const fileError=ref('')
const single=computed(()=>props.mode==='single')
const supported=/\.(pdf|docx?|png|jpe?g|webp)$/i
const labels:Record<State,string>={ready:'待导入',sending:'上传中',parsing:'等待解析',published:'已完成',stored:'已上传 FTP',archived:'已归档',failed:'失败',unsupported:'已跳过'}
const final=computed(()=>items.value.filter(row=>['published','archived','failed','unsupported'].includes(row.state)).length)
const ready=computed(()=>items.value.filter(row=>row.state==='ready').length)
const openJobs=computed(()=>{
  const ids=new Set(props.departments?.map(row=>row.id))
  return props.jobs.filter(row=>row.status==='open' && row.manageable && ids.has(row.department_id)
    && ftpJobs.value.get(row.id)?.department_id===row.department_id)
})
const departmentJobs=computed(()=>openJobs.value.filter(row=>row.department_id===department.value))
const activeJob=computed(()=>departmentJobs.value.find(row=>row.id===job.value))
watch(()=>props.modelValue,async open=>{
  if (!open) return
  if (props.archivePath) {
    ftpReady.value=true
    return
  }
  ftpLoading.value=true
  ftpReady.value=false
  try {
    const catalog=await fetchCatalog()
    ftpJobs.value=new Map(catalog.folders.flatMap(row=>row.job_id && !row.roster ? [[row.job_id,row]] : []))
    ftpReady.value=true
    fileError.value=''
  } catch (error) { fileError.value=(error as Error).message }
  finally { ftpLoading.value=false }
},{immediate:true})
function requestId() {
  const bytes=crypto.getRandomValues(new Uint8Array(16))
  bytes[6]=(bytes[6]&15)|64
  bytes[8]=(bytes[8]&63)|128
  const hex=Array.from(bytes,byte=>byte.toString(16).padStart(2,'0')).join('')
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-')
}
let poller:ReturnType<typeof setTimeout>|undefined
let disposed=false
let nextScan=0
watch([()=>props.modelValue,openJobs],([open,jobs])=>{
  if (!open || locked.value || activeJob.value || department.value!==undefined) return
  const preferred=jobs.find(row=>row.id===props.preferredJob)
  if (preferred) {
    department.value=preferred.department_id
    job.value=preferred.id
  }
})
function pick(selection:File[]) {
  fileError.value=''
  if(!selection.length) return
  if(single.value && selection.length!==1){fileError.value='请选择一份简历。';return}
  if(selection.length>500){fileError.value='一次最多选择 500 个文件。请拆分文件夹后重试。';return}
  items.value=selection.map(file=>{
    const valid=supported.test(file.name) && file.size>0 && file.size<=20*1024*1024
    return {file,path:file.webkitRelativePath || file.name,key:requestId(),state:valid?'ready':'unsupported',
      message:valid?undefined:!supported.test(file.name)?'格式不支持':'文件为空或超过 20 MB'}
  })
}
function pickInput(input:HTMLInputElement) {
  pick(Array.from(input.files ?? []))
  input.value=''
}
async function submit() {
  const selected=activeJob.value?.id
  const archivePath=props.archivePath
  if(disposed || (!selected && !archivePath) || active.value || !ready.value || !ftpReady.value) return
  fileError.value=''
  active.value=true
  emit('uploading',true)
  const queue=items.value.filter(row=>row.state==='ready')
  let index=0
  async function uploadNext() {
    while(!disposed && index<queue.length) {
      const row=queue[index++]
      row.state='sending';row.message=undefined
      const body = new FormData()
      body.append('file',row.file)
      try {
        if (archivePath) {
          await uploadArchiveResume(archivePath,body)
          row.state='archived'
          continue
        }
        await api.upload('/job-catalog/jobs/'+selected+'/uploads?request_id='+row.key,body)
        row.ftpJob=selected
        row.state='stored'
        row.message='等待登记和解析'
      } catch(error) {
        row.state='failed';row.message=(error as Error).message
      }
    }
  }
  await Promise.all(Array.from({length:Math.min(3,queue.length)},uploadNext))
  active.value=false
  emit('uploading',false)
  if(!disposed) {
    if (archivePath) {
      if(queue.some(row=>row.state==='archived')) emit('archived',archivePath)
      return
    }
    if(!poller && items.value.some(row=>row.state==='parsing' || row.state==='stored')) poller=setTimeout(poll,3000)
  }
}
async function poll() {
  poller=undefined
  if(disposed) return
  const pending=items.value.filter(row=>row.state==='parsing' || row.state==='stored')
  if(!pending.length) return
  const start=nextScan%pending.length
  const batch=Array.from({length:Math.min(20,pending.length)},(_,index)=>pending[(start+index)%pending.length])
  nextScan=start+batch.length
  let changed=false
  await Promise.all(batch.map(async row=>{
    try {
      const endpoint='/job-catalog/jobs/'+row.ftpJob+'/uploads/'+row.key
      const data=await api.get<{status:string;fail_reason?:string|null;application_id?:number}>(endpoint)
      if(data.application_id && !row.id){
        row.id=data.application_id
        row.state='parsing'
        row.message=undefined
        changed=true
      }
      if(data.status==='published' || data.status==='failed'){
        if(data.status==='failed' && !row.id) row.key=requestId()
        row.state=data.status
        row.message=data.fail_reason || undefined
        changed=true
      }
    } catch { /* Leave the server-side parse in progress after transient network errors. */ }
  }))
  if(changed && !disposed) {
    const imported=items.value.filter(row=>row.id && row.ftpJob)
    for (const target of new Set(imported.map(row=>row.ftpJob!))) {
      emit('updated',target)
      emit('imported',target,imported.filter(row=>row.ftpJob===target).map(row=>({id:row.id!,filename:row.file.name})))
    }
  }
  if(!disposed && !poller && items.value.some(row=>row.state==='parsing' || row.state==='stored')) poller=setTimeout(poll,4200)
}
function retry(row:BatchItem) {
  if(active.value || row.state!=='failed' || row.id) return
  row.state='ready'
}
function selectResume(row:BatchItem) {
  if(!row.id || !row.ftpJob) return
  emit('update:modelValue',false)
  emit('select-resume',row.ftpJob,row.id)
}
const locked=computed(()=>active.value || items.value.some(row=>row.state==='parsing' || row.state==='stored'))
onBeforeUnmount(()=>{disposed=true;if(poller)clearTimeout(poller)})
</script>
<template>
  <ElDialog :model-value="modelValue" :title="single?'单份导入简历':'批量导入简历'" width="min(640px, 95vw)" append-to-body align-center
    :close-on-click-modal="false" @update:model-value="emit('update:modelValue',$event)">
    <div class="batch-controls">
      <p v-if="archivePath" class="hire-muted">归档目录 {{ archivePath }} · 导入后在人才库标记为已入职</p>
      <template v-else>
        <label>部门 <ElSelect v-model="department" placeholder="选择部门" aria-label="导入部门"
          :disabled="locked || ftpLoading" @change="job=undefined">
          <ElOption v-for="dept in departments" :key="dept.id" :value="dept.id" :label="dept.name"/>
        </ElSelect></label>
        <label>导入岗位 <ElSelect v-model="job" :placeholder="department && !departmentJobs.length ? '该部门无可导入岗位' : '选择招聘中岗位'"
          aria-label="导入岗位" :disabled="locked || ftpLoading || !department || !departmentJobs.length">
          <ElOption v-for="row in departmentJobs" :key="row.id" :value="row.id"
            :label="ftpJobs.get(row.id)?.path.replaceAll('/',' / ')"/>
        </ElSelect></label>
        <p v-if="activeJob" class="hire-muted">文件保存到所选 FTP 岗位目录，随后在后台登记和解析。</p>
      </template>
      <FilePickerZone v-if="single" :title="items.length?'更换文件':'选择或拖入一份简历'"
        hint="PDF、Word、图片，单份不超过 20 MB" :disabled="locked" @browse="files?.click()" @drop="pick"/>
      <FilePickerZone v-else folder title="选择文件夹" hint="同时读取文件夹及子文件夹中的简历"
        :disabled="locked" @browse="folder?.click()"/>
      <input v-if="!single" ref="folder" type="file" webkitdirectory multiple hidden @change="pickInput($event.target as HTMLInputElement)">
      <input ref="files" type="file" accept=".pdf,.doc,.docx,.png,.jpg,.jpeg,.webp" :multiple="!single" hidden
        @change="pickInput($event.target as HTMLInputElement)">
      <div v-if="!single" class="batch-help"><span>PDF、Word、图片，单份不超过 20 MB</span>
        <ElButton text type="primary" :disabled="locked" @click="files?.click()">也可选择多个文件</ElButton></div>
      <p v-if="fileError" class="hire-error" role="alert">{{ fileError }}</p>
      <p v-if="!archivePath && ftpReady && !openJobs.length" class="hire-muted">当前无可导入的招聘中岗位。</p>
      <template v-if="items.length">
        <div v-if="!single" class="batch-progress"><span>已处理 {{ final }} / {{ items.length }}</span><ElProgress :percentage="Math.round(final/items.length*100)" /></div>
        <ul class="batch-list">
          <li v-for="row in items" :key="row.key">
            <div><strong :title="row.path">{{ row.path }}</strong><small v-if="row.message">{{ row.message }}</small></div>
          <ElTag size="small" :type="row.state==='failed'?'danger':['published','stored','archived'].includes(row.state)?'success':'info'">{{ labels[row.state] }}</ElTag>
            <ElButton v-if="row.id && !active" text type="primary" @click="selectResume(row)">查看简历</ElButton>
            <ElButton v-if="row.state==='failed' && !row.id" text type="primary" @click="retry(row)">重试</ElButton>
          </li>
        </ul>
      </template>
    </div>
    <template #footer><ElButton @click="emit('update:modelValue',false)">{{ locked?'在后台处理':'关闭' }}</ElButton>
      <ElButton v-if="ready || active" type="primary" :icon="CloudUploadOutline" :loading="active" :disabled="(!archivePath && !activeJob) || ftpLoading || !ftpReady" @click="submit">导入{{ !single && ready?' '+ready+' 份':'' }}</ElButton></template>
  </ElDialog>
</template>
<style scoped>
.batch-controls {display:grid;gap:12px}.batch-controls label {display:grid;gap:6px}
.batch-help,.batch-progress {display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;color:var(--hire-muted)}
.batch-progress :deep(.el-progress) {width:45%}
.batch-list {max-height:210px;overflow:auto;list-style:none; border:1px solid var(--hire-line);border-radius:9px;background:#fbfdfd}
.batch-list li {display:flex;align-items:center;gap:8px;padding:9px 11px;border-bottom:1px solid var(--hire-line);transition:background-color var(--rs-motion-fast)}
.batch-list li:hover {background:var(--rs-primary-softer)}
.batch-list li:last-child{border-bottom:0}
.batch-list li>div {flex:1;min-width:0}.batch-list strong,.batch-list small{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.batch-list small{color:#926166}
</style>
