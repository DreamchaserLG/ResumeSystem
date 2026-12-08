<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { DocumentTextOutline } from '@vicons/ionicons5'
import { ElButton, ElDialog, ElInput, ElMessage, ElOptionGroup, ElPagination, ElSelect, ElOption, ElTag, ElTooltip } from 'element-plus'
import { api } from '@/api/client'
import { jobStatusLabel, locationText, resumeTagLabel, schoolTagLabels, targetRoleLabel, type JobCandidatePage,
  type JobEvidenceReport, type JobEvidenceSource, type ResumeCard, type TransferJob } from '@/api/hr'
import JobMatchDetails from '@/components/JobMatchDetails.vue'
import JobPostingDetails from '@/components/JobPostingDetails.vue'
import ResumeBook from '@/components/ResumeBook.vue'
import CandidateAvatar from '@/components/CandidateAvatar.vue'

type CandidateRow = JobCandidatePage['items'][number]
const route=useRoute()
const router=useRouter()
const data=ref<JobCandidatePage>()
const page=ref(1)
const pool=ref<'linked'|'unassigned'>('linked')
const size=ref(20)
const loading=ref(false)
const error=ref('')
const selectedId=ref<number>()
const reportVisible=ref(false)
const jobId=computed(()=>String(route.params.jobId || ''))
/* 头像按行加载，由卡片在照片缺失时显示头像图标。 */
const avatars=ref(new Map<number,string>())
let avatarUrls:string[]=[]
function releaseAvatars() {for(const url of avatarUrls) URL.revokeObjectURL(url);avatarUrls=[];avatars.value=new Map()}
async function loadAvatars(items:CandidateRow[], seq:number) {
  const results=await Promise.allSettled(items.filter(item=>item.has_avatar && item.version_id)
    .map(async item=>[item.id,await api.get<Blob>('/hr/applications/'+item.id+'/avatar?version='+item.version_id)] as const))
  if(seq!==avatarSequence) return
  const next=new Map<number,string>()
  for(const result of results) if(result.status==='fulfilled') next.set(result.value[0],URL.createObjectURL(result.value[1]))
  avatars.value=next;avatarUrls=[...next.values()]
}
let requestSequence=0
let avatarSequence=0
function avatarKeys(items:CandidateRow[]) {
  return items.filter(row=>row.has_avatar).map(row=>row.id+':'+row.version_id).sort().join(',')
}
async function load(background=false) {
  const seq=++requestSequence
  if (!background) {error.value=''; loading.value=true}
  try {
    const result=await api.get<JobCandidatePage>('/jobs/'+encodeURIComponent(jobId.value)+'/candidates?'+new URLSearchParams({page:String(page.value),size:String(size.value),view:'summary',pool:pool.value}))
    if(seq!==requestSequence) return
    const photosChanged=avatarKeys(data.value?.items ?? [])!==avatarKeys(result.items)
    data.value=result
    if (!background) selectedId.value=undefined
    if (photosChanged || !background) {
      releaseAvatars()
      void loadAvatars(result.items,++avatarSequence)
    }
    /* 调剂目标列表进页直显：首个候选人可作 options 查询键（同页候选人同岗位，排除项一致）。 */
    if(!transferLoaded.value && !transferLoading.value && result.items.length) void ensureTransferJobs(result.items[0].id)
  } catch (cause) {
    if(seq===requestSequence && !background) {error.value=(cause as Error).message;data.value=undefined;++avatarSequence;releaseAvatars()}
  }
  finally {if(seq===requestSequence)loading.value=false}
}
watch([jobId,page,size,pool],([id],previous)=>{
  if(id!==previous?.[0]) {
    data.value=undefined
    if(page.value!==1 || pool.value!=='linked') {page.value=1;pool.value='linked';return}
  }
  void load()
},{immediate:true})
const selected=computed<CandidateRow|undefined>(()=>data.value?.items.find(item=>item.id===selectedId.value))
function degreeLine(tags:ResumeCard['tags']) {
  const degree=tags.find(tag=>tag.type==='degree')
  const tiers=tags.filter(tag=>tag.type==='school' && schoolTagLabels[tag.value]).map(tag=>schoolTagLabels[tag.value])
  const degreeText=degree?resumeTagLabel(degree):''
  return tiers.length ? (degreeText?degreeText+'（'+tiers.join('/')+'）':tiers.join('/')) : degreeText
}
function experienceText(tags:ResumeCard['tags']) {
  const tag=tags.find(tag=>tag.type==='experience')
  const months=tag?Number(tag.value):NaN
  if(!Number.isFinite(months) || months<=0) return ''
  if(months<12) return '1 年以内'
  return Math.floor(months/12)+' 年工作经验'
}
function selectCandidate(row:CandidateRow) { selectedId.value=row.id;reportVisible.value=true }
function toggleReport() {
  if(!reportVisible.value && !selected.value) selectedId.value=data.value?.items[0]?.id
  reportVisible.value=!reportVisible.value
}
function openProfile(id:number) {
  const query=pool.value==='linked' ? {job:jobId.value,candidate:String(id)} : {candidate:String(id)}
  void router.push({name:'applications',query})
}
function changePool(value:'linked'|'unassigned') {
  pool.value=value
  page.value=1
  selectedId.value=undefined
  reportVisible.value=false
}

/* —— 调剂：候选人拖拽或行内「调整到」转移到其他岗位，成功后异步重算匹配度 —— */
const transferJobs=ref<TransferJob[]>([])
const transferLoaded=ref(false)
const transferLoading=ref(false)
const transferDialog=ref(false)
const transferApp=ref<CandidateRow>()
const transferJobId=ref<number|''>('')
const transferReason=ref('')
const transferBusy=ref(false)
const transferError=ref('')
const dropJobId=ref<number>()
const dragScale=ref(new Map<number,number>())
let dragging:CandidateRow|undefined
let scaleRaf=0
function resetDragScale() {
  if(scaleRaf) {cancelAnimationFrame(scaleRaf);scaleRaf=0}
  dragScale.value=new Map()
}
function onSideDragOver(event:DragEvent) {
  /* 磁性放大：按光标到各岗位卡片中心的距离衰减缩放（近大远小），
     最近项同时作为投放目标高亮；rAF 节流避免 dragover 高频重算。 */
  if(!dragging) return
  if(scaleRaf) return
  const x=event.clientX, y=event.clientY
  scaleRaf=requestAnimationFrame(()=>{
    scaleRaf=0
    const items=Array.from(document.querySelectorAll<HTMLElement>('.transfer-target[data-job-id]'))
    let nearest={id:-1, dist:Number.POSITIVE_INFINITY}
    const next=new Map<number,number>()
    for(const el of items){
      const id=Number(el.dataset.jobId)
      const rect=el.getBoundingClientRect()
      const dist=Math.hypot(x-(rect.left+rect.width/2), y-(rect.top+rect.height/2))
      const scale=1+0.09*Math.max(0,1-dist/150)
      if(scale>1.001) next.set(id,scale)
      if(dist<nearest.dist) nearest={id,dist}
    }
    dragScale.value=next
    if(nearest.id>0) dropJobId.value=nearest.id
  })
}
async function ensureTransferJobs(applicationId:number) {
  /* 同页候选人同属一个岗位，options 排除项一致，首次交互加载一次全页共享。 */
  if(transferLoaded.value || transferLoading.value) return
  transferLoading.value=true
  try {
    transferJobs.value=(await api.get<{items:TransferJob[]}>('/hr/applications/'+applicationId+'/transfer-options')).items
    transferLoaded.value=true
  } catch(cause) { transferError.value=(cause as Error).message }
  finally { transferLoading.value=false }
}
function openTransfer(row:CandidateRow, presetJob?:number) {
  transferApp.value=row
  transferJobId.value=presetJob ?? ''
  transferReason.value=''
  transferError.value=''
  transferDialog.value=true
  void ensureTransferJobs(row.id)
}
async function confirmTransfer() {
  const application=transferApp.value
  if(!application || !transferJobId.value) return
  transferBusy.value=true; transferError.value=''
  try {
    const result=await api.post<{job_id:number; remains_visible:boolean}>(
      '/hr/applications/'+application.id+'/transfer',
      {job_id:transferJobId.value, reason:transferReason.value, workflow_version:application.workflow_version})
    const target=transferJobs.value.find(job=>job.id===result.job_id)
    ElMessage.success('已调整至「'+(target?.title||'目标岗位')+'」，匹配度正在重新计算')
    transferDialog.value=false
    transferLoaded.value=false
    void load()
  } catch(cause) { transferError.value=(cause as Error).message }
  finally { transferBusy.value=false }
}
function onDragStart(event:DragEvent,row:CandidateRow) {
  dragging=row
  resetDragScale()
  event.dataTransfer?.setData('text/plain',String(row.id))
  if(event.dataTransfer) event.dataTransfer.effectAllowed='move'
}
function onDragEnd() {
  dragging=undefined; dropJobId.value=undefined; resetDragScale()
}
function onDrop(job:TransferJob) {
  const row=dragging
  dragging=undefined; dropJobId.value=undefined; resetDragScale()
  if(row) openTransfer(row,job.id)
}
function onDropZone() {
  /* 光标落在卡片间隙时：按磁性最近项预选目标岗位。 */
  const row=dragging
  const preset=dropJobId.value ?? undefined
  dragging=undefined; dropJobId.value=undefined; resetDragScale()
  if(row) openTransfer(row,preset)
}
/* 目标岗位按部门分级：保持后端排序（当前部门在前），分组供列表与下拉共用。 */
const transferGroups=computed(()=>{
  const groups:{name:string; jobs:TransferJob[]}[]=[]
  const index=new Map<string,{name:string; jobs:TransferJob[]}>()
  for(const job of transferJobs.value){
    let group=index.get(job.department_name)
    if(!group){ group={name:job.department_name,jobs:[]}; index.set(job.department_name,group); groups.push(group) }
    group.jobs.push(job)
  }
  return groups
})

const profileName=computed(()=>selected.value?.name || '申请 #'+(selected.value?.id ?? '—'))
const report=ref<JobEvidenceReport>()
const reportError=ref('')
const reportLoading=ref(false)
const previewVisible=ref(false)
const previewPage=ref(1)
let reportSequence=0

const retrievalLabels = {
  ranked:'已匹配', evidence_outside_recall:'已匹配',
  no_evidence:'暂无符合项', unindexed:'待评分',
  needs_review:'暂无匹配度', outside_requirements:'暂无匹配度',
}
const statusLabels = {
  related:'相关', supported:'符合', not_met:'未达要求',
}
const evidenceKinds:Record<string,string> = {
  work:'工作经历', internship:'实习经历', project:'项目经历', campus_project:'校园项目',skill:'技能原文',
}
const formatPoints=(value:number)=>value.toLocaleString('zh-CN',{maximumFractionDigits:2,minimumFractionDigits:2})
const matchedSkills=computed(() => (report.value?.requirements ?? [])
  .filter(item => item.kind==='skill' && item.status==='supported')
  .sort((a,b) => Number(b.mandatory) - Number(a.mandatory))
  .map(item => item.text))
const blockIds=computed(()=>new Set(report.value?.evidence_blocks.map(block=>block.record_no)))
function showBlock(recordNo:number) {
  const element=document.getElementById('job-evidence-'+recordNo)
  element?.focus({preventScroll:true})
  element?.scrollIntoView({block:'nearest'})
}
function uniqueLocations(sources:JobEvidenceSource[]) {
  return [...new Map(sources.map(source=>[locationText(source.locator),source])).values()]
}
const reportGroups=computed(()=>[
  {label:'岗位职责',kinds:['duty','role']},
  {label:'必备与加分技能',kinds:['skill']},
  {label:'任职要求',kinds:['qualification','qualification_check']},
  {label:'学历、年限与资格门槛',kinds:['degree','months']},
].map(group=>({...group,items:report.value?.requirements.filter(item=>group.kinds.includes(item.kind)) || []}))
  .filter(group=>group.items.length))

async function loadReport() {
  const seq=++reportSequence
  const candidate=selected.value
  report.value=undefined
  reportError.value=''
  reportLoading.value=false
  if(!candidate || !reportVisible.value) return
  reportLoading.value=true
  try {
    const result=await api.get<JobEvidenceReport>('/jobs/'+encodeURIComponent(jobId.value)+'/candidates/'+candidate.id+'/evidence?'+new URLSearchParams({pool:pool.value}))
    if(seq!==reportSequence) return
    if(result.version_id!==candidate.version_id) {
      reportError.value='简历版本已更新，请刷新候选人列表。'
      return
    }
    report.value=result
  } catch(cause) {
    if(seq===reportSequence) reportError.value=(cause as Error).message
  } finally { if(seq===reportSequence) reportLoading.value=false }
}
watch([selected,reportVisible],()=>{previewVisible.value=false;void loadReport()})
function openEvidence(source:JobEvidenceSource) {
  previewPage.value=source.locator.page || 1
  previewVisible.value=true
}
let refreshBusy=false
const listTimer=setInterval(async ()=>{
  if (!data.value || loading.value || refreshBusy || dragging || document.hidden) return
  refreshBusy=true
  try { await load(true) } finally { refreshBusy=false }
},20000)
onBeforeUnmount(()=>{clearInterval(listTimer);requestSequence++;avatarSequence++;reportSequence++;releaseAvatars()})
</script>

<template>
  <main class="hire-page job-candidates-page">
    <header class="hire-heading job-candidates-heading">
      <div>
        <h1>{{ data?.job.title || '岗位候选人' }}</h1>
        <p v-if="data">{{ data.job.department_name }} · {{ data.job.category || '关联候选人' }}</p>
      </div>
      <div class="job-heading-actions">
        <ElTag v-if="data" :type="data.job.status==='open'?'success':data.job.status==='paused'?'warning':'info'" effect="light">{{ jobStatusLabel(data.job.status) }}</ElTag>
      </div>
    </header>
    <p v-if="error" class="hire-error" role="alert">{{ error }} <ElButton text type="primary" @click="load()">重试</ElButton></p>
    <p v-else-if="!data" class="hire-muted" role="status">正在加载候选人…</p>
    <template v-if="data">
      <section class="candidate-workbench" :class="{ 'report-collapsed':!reportVisible }" :aria-busy="loading">
        <aside class="hire-surface job-side-panel" aria-label="岗位信息与调整目标">
          <div class="side-field"><span>{{ data.job.recruitment_window_is_reference ? '招聘期限 · 参考排期' : '招聘期限' }}</span><strong>{{ data.job.recruitment_start || '未设置' }} 至 {{ data.job.recruitment_end || '未设置' }}</strong></div>
          <div class="side-field"><span>必备技能</span><div class="job-tags"><ElTag v-for="tag in data.job.required_skills" :key="tag" effect="plain" size="small">{{ tag }}</ElTag><strong v-if="!data.job.required_skills.length">未设置</strong></div></div>
          <div class="side-field"><span>工作经验要求</span><div class="job-tags"><ElTag v-for="tag in data.job.experience_tags" :key="tag" effect="plain" size="small">{{ tag }}</ElTag><strong v-if="!data.job.experience_tags.length">未设置</strong></div></div>
          <details v-if="data.job.jd || data.job.requirements" class="side-posting">
            <summary>岗位职责、任职要求与来源</summary>
            <JobPostingDetails :job="data.job"/>
          </details>
          <section class="transfer-targets" aria-label="调整到其他岗位" @dragover.prevent="onSideDragOver" @drop.prevent="onDropZone">
            <header class="transfer-targets-title">
              <h3>调整到其他岗位</h3>
              <p>把右侧候选人拖到目标岗位，或用其「调整到」按钮。</p>
            </header>
            <p v-if="transferLoading" class="hire-muted" role="status">正在加载可选岗位…</p>
            <p v-else-if="transferLoaded && !transferJobs.length" class="hire-muted">暂无其他开放岗位。</p>
            <p v-else-if="!transferLoaded" class="hire-muted">候选人加载后此处显示可选岗位。</p>
            <ul v-else class="transfer-target-list">
              <li v-for="group in transferGroups" :key="group.name" class="transfer-group">
                <span class="transfer-group-name">{{ group.name }}</span>
                <ul class="transfer-group-jobs">
                  <li v-for="job in group.jobs" :key="job.id" class="transfer-target"
                      :data-job-id="job.id"
                      :class="{ 'drop-active':dropJobId===job.id }"
                      :style="{ transform:`scale(${dragScale.get(job.id) ?? 1})` }"
                      @drop.prevent="onDrop(job)">
                    <strong>{{ job.title }}</strong>
                  </li>
                </ul>
              </li>
            </ul>
          </section>
        </aside>
        <section class="hire-surface candidate-job-list">
          <header class="candidates-title">
            <div>
              <h2>{{ pool==='linked' ? '关联简历' : '待关联简历' }} <span>{{ data.total }} 份</span></h2>
              <p v-if="data.retrieval?.source==='pending'">岗位索引待更新。</p>
              <p v-else>按匹配度从高到低排序 · 已索引 {{ data.retrieval?.indexed || 0 }} 份。</p>
              <p v-if="pool==='unassigned'">按本岗位试算匹配度，供关联岗位时参考。</p>
            </div>
            <div class="candidate-list-actions">
              <ElTooltip content="打开候选人工作台" placement="bottom"><ElButton circle aria-label="打开候选人工作台" :disabled="!selected" @click="selected && openProfile(selected.id)"><DocumentTextOutline aria-hidden="true"/></ElButton></ElTooltip>
              <button type="button" class="report-toggle" :aria-pressed="reportVisible"
                :title="reportVisible?'收起匹配报告':'展开匹配报告'" :aria-label="reportVisible?'收起匹配报告':'展开匹配报告'" @click="toggleReport">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true" focusable="false">
                  <rect x="3" y="4.5" width="18" height="15" rx="3"/>
                  <path v-if="!reportVisible" d="M9.5 4.5v15"/>
                  <path v-else d="M14.5 4.5v15"/>
                </svg>
              </button>
            </div>
          </header>
          <nav v-if="data.unassigned_total" class="candidate-pools" aria-label="简历范围">
            <button type="button" :aria-pressed="pool==='linked'" @click="changePool('linked')">关联简历</button>
            <button type="button" :aria-pressed="pool==='unassigned'" @click="changePool('unassigned')">待关联 {{ data.unassigned_total }}</button>
          </nav>
          <div class="candidate-grid-head" aria-hidden="true"><span>候选人</span><span>岗位匹配度</span></div>
          <div v-if="data.items.length" class="candidate-rows" role="list" aria-label="关联候选人列表">
            <article v-for="row in data.items" :key="row.id" class="candidate-row" :class="{selected:row.id===selected?.id,'drag-enabled':pool==='linked'}" role="listitem" tabindex="0" :draggable="pool==='linked'" @dragstart="onDragStart($event,row)" @dragend="onDragEnd" @click="selectCandidate(row)" @keydown.enter="selectCandidate(row)">
              <div class="candidate-person">
                <CandidateAvatar class="candidate-avatar" :src="avatars.get(row.id)" :gender="row.gender">
                  <span>{{ (row.name || '简历').slice(0,2) }}</span>
                </CandidateAvatar>
                <div class="candidate-person-info">
                  <div class="candidate-name-line">
                    <button type="button" class="candidate-name" @click.stop="openProfile(row.id)">{{ row.name || '申请 #'+row.id }}</button>
                    <span v-if="degreeLine(row.tags)" class="degree-inline">{{ degreeLine(row.tags) }}</span>
                  </div>
                  <small>{{ [targetRoleLabel(row.target_role) || row.job_title, row.tags.find(tag=>tag.type==='student')?.value, experienceText(row.tags)].filter(Boolean).join(' · ') || '—' }}</small>
                </div>
              </div>
              <div class="candidate-progress">
                <template v-if="row.match_score">
                  <strong class="candidate-score">{{ formatPoints(row.match_score.total) }}<span>%</span></strong>
                  <small v-if="row.match_score.missing_required_skills.length">缺失必备技能 {{ row.match_score.missing_required_skills.length }} 项</small>
                </template>
                <span v-else-if="row.retrieval_status">{{ retrievalLabels[row.retrieval_status] }}</span>
                <span v-else class="progress-empty">{{ row.match_pending ? '待匹配' : '待评分' }}</span>
                <button v-if="pool==='linked'" type="button" class="candidate-transfer" :aria-label="'调整 '+(row.name||'申请 #'+row.id)+' 到其他岗位'" @click.stop="openTransfer(row)">调整到…</button>
              </div>
            </article>
          </div>
          <p v-else class="hire-empty">{{ loading ? '正在加载…' : pool==='linked' ? '该岗位暂未关联简历' : '该部门暂无待关联简历' }}</p>
          <footer class="candidate-job-pagination"><span>每页</span><ElSelect v-model="size" size="small" aria-label="每页候选人数"><ElOption v-for="option in [10,20,30,50]" :key="option" :label="option+' 条'" :value="option"/></ElSelect><ElPagination v-model:current-page="page" :page-size="size" :total="data.total" :pager-count="5" layout="total, prev, pager, next"/></footer>
        </section>
        <aside v-if="reportVisible && selected" class="hire-surface explain-report" aria-label="岗位匹配详情">
          <header class="report-title">
            <div><span class="report-eyebrow">岗位匹配详情</span><h2>{{ profileName }}</h2></div>
            <span v-if="report?.status" class="report-status">{{ retrievalLabels[report.status] }}</span>
          </header>
          <div class="report-scroll" :aria-busy="reportLoading">
            <p v-if="reportError" class="hire-error" role="alert">{{ reportError }} <ElButton text @click="loadReport">重试</ElButton></p>
            <p v-else-if="reportLoading" class="hire-muted" role="status">正在加载匹配详情…</p>
            <template v-else-if="report">
              <JobMatchDetails v-if="report.score" :score="report.score" :matched-skills="matchedSkills"/>
              <p v-if="!report.requirements.length" class="hire-muted">当前暂无可核对的岗位要求。</p>
              <section v-for="group in reportGroups" :key="group.label" class="evidence-group">
                <h3>{{ group.label }}</h3>
                <article v-for="item in group.items" :key="item.id" class="evidence-item">
                  <div class="evidence-heading">
                    <p>{{ item.text }}</p>
                    <ElTag v-if="item.status==='related' || item.status==='supported' || item.status==='not_met'" size="small" effect="plain" :type="item.status==='supported'?'success':item.status==='not_met'?'danger':item.status==='related'?'primary':'info'">
                      {{ statusLabels[item.status] }}
                    </ElTag>
                  </div>
                  <div v-if="item.record_no!==null && blockIds.has(item.record_no)" class="evidence-meta">
                    <button type="button" class="evidence-jump" @click="showBlock(item.record_no)">查看完整经历</button>
                  </div>
                </article>
              </section>
              <section v-if="report.evidence_blocks.length" class="evidence-group" aria-label="关联经历原文">
                <h3>关联经历原文</h3>
                <article v-for="block in report.evidence_blocks" :id="'job-evidence-'+block.record_no"
                  :key="block.record_no" class="evidence-item evidence-block" tabindex="-1">
                  <h4>{{ evidenceKinds[block.kind] || '简历原文' }}</h4>
                  <p>{{ block.text }}</p>
                  <div class="evidence-meta">
                    <template v-for="location in uniqueLocations(block.locations)" :key="location.span_no">
                      <ElButton v-if="selected.page_count && location.locator.page" link type="primary" @click="openEvidence(location)">打开{{ locationText(location.locator) }}</ElButton>
                      <small v-else>{{ locationText(location.locator) }}</small>
                    </template>
                  </div>
                </article>
              </section>
            </template>
          </div>
        </aside>
      </section>
      <ElDialog v-model="previewVisible" title="简历原文" width="min(840px, 96vw)" destroy-on-close>
        <ResumeBook v-if="selected && previewVisible" class="evidence-preview" :resume="selected"
          :avatar-url="avatars.get(selected.id)" :initial-page="previewPage" embedded/>
      </ElDialog>
      <ElDialog v-model="transferDialog" title="调整候选人到其他岗位" width="min(460px, 94vw)" destroy-on-close>
        <div v-if="transferApp" class="transfer-form">
          <p class="transfer-context">将 <strong>{{ transferApp.name || '申请 #'+transferApp.id }}</strong> 从「{{ data?.job.title }}」调整到：</p>
          <ElSelect v-model="transferJobId" filterable placeholder="选择目标岗位" aria-label="目标岗位" style="width:100%">
            <ElOptionGroup v-for="group in transferGroups" :key="group.name" :label="group.name">
              <ElOption v-for="job in group.jobs" :key="job.id" :value="job.id" :label="job.title"/>
            </ElOptionGroup>
          </ElSelect>
          <ElInput v-model="transferReason" type="textarea" :rows="2" maxlength="300" show-word-limit placeholder="调剂原因（必填）" aria-label="调剂原因"/>
          <p v-if="transferError" class="hire-error" role="alert">{{ transferError }}</p>
        </div>
        <template #footer>
          <ElButton @click="transferDialog=false">取消</ElButton>
          <ElButton type="primary" :loading="transferBusy" :disabled="!transferJobId || !transferReason.trim()" @click="confirmTransfer">确认调整</ElButton>
        </template>
      </ElDialog>
    </template>
  </main>
</template>

<style scoped>
.job-candidates-heading { margin-bottom:9px; }
.job-heading-actions,.candidate-list-actions { display:flex;align-items:center;gap:8px; }
.candidate-list-actions :deep(.el-button),.report-toggle { width:31px;height:31px;padding:0; }
.candidate-list-actions :deep(svg) { width:16px;height:16px; }
.report-toggle { display:grid;place-items:center;border:1px solid var(--hire-line);border-radius:50%;background:var(--hire-paper);color:#54707f;cursor:pointer; }
.report-toggle:hover,.report-toggle[aria-pressed=true] { border-color:var(--hire-accent);background:var(--hire-soft);color:var(--hire-accent-dark); }
.candidate-workbench { display:grid;grid-template-columns:clamp(290px,23vw,360px) minmax(0,1fr) clamp(370px,35vw,500px);gap:16px;align-items:start; }
.candidate-workbench.report-collapsed { grid-template-columns:clamp(290px,23vw,360px) minmax(0,1fr); }
.job-side-panel { position:sticky;top:12px;display:grid;gap:13px;align-content:start;padding:15px 16px;max-height:calc(100dvh - var(--rs-header-height) - 24px);overflow:auto; }
.side-field { display:grid;gap:6px;align-content:start; }
.side-field span { color:var(--hire-muted);font-size:12px; }
.side-field strong { font-size:13px;font-weight:650; }
.job-tags { display:flex;gap:5px;flex-wrap:wrap; }
.side-posting { border-top:1px solid var(--hire-line);padding-top:11px; }
.side-posting>summary { cursor:pointer;color:var(--hire-accent-dark);font-weight:650; }
.side-posting[open]>summary { margin-bottom:12px; }
.transfer-targets { border-top:1px solid var(--hire-line);padding-top:13px;display:grid;gap:9px; }
.transfer-targets-title h3 { font-size:14px; }
.transfer-targets-title p { margin-top:3px;color:var(--hire-muted);font-size:12px; }
.transfer-target-list { display:grid;gap:11px;margin:0;padding:0;list-style:none; }
.transfer-group { display:grid;gap:6px; }
.transfer-group-name { color:var(--hire-muted);font-size:11px;font-weight:650;letter-spacing:.4px; }
.transfer-group-jobs { display:grid;gap:6px;margin:0;padding:0;list-style:none; }
.transfer-target { display:block;padding:7px 10px;border:1px solid var(--hire-line);border-radius:8px;background:white;color:var(--hire-ink);font-size:13px;font-weight:520;cursor:copy;transform-origin:center;will-change:transform;transition:transform .15s ease,border-color .15s,background .15s,box-shadow .15s; }
.transfer-target:hover,.transfer-target.drop-active { border-color:var(--hire-accent);background:var(--hire-soft); }
.transfer-target.drop-active { box-shadow:inset 0 0 0 1px var(--hire-accent); }
.candidate-transfer { display:block;margin-top:5px;border:0;padding:0;background:none;color:var(--hire-accent-dark);font-size:11px;cursor:pointer;text-align:left; }
.candidate-transfer:hover { text-decoration:underline; }
.transfer-form { display:grid;gap:12px; }
.transfer-context { margin:0;font-size:13px;color:var(--hire-muted); }
.transfer-context strong { color:var(--hire-ink); }
.candidate-job-list { overflow:hidden; }
.candidates-title { display:flex;justify-content:space-between;align-items:center;gap:14px;padding:14px 17px;border-bottom:1px solid var(--hire-line); }
.candidates-title h2 { font-size:16px; }
.candidates-title h2 span,.candidates-title p { color:var(--hire-muted);font-size:12px;font-weight:400; }
.candidates-title p { margin-top:5px; }
.candidate-grid-head,.candidate-row { display:grid;grid-template-columns:minmax(0,1fr) minmax(94px,.35fr);gap:10px;align-items:center; }
.candidate-grid-head { padding:9px 17px;background:#f7f9fa;color:var(--hire-muted);font-size:12px; }
.candidate-row { padding:12px 17px;border-bottom:1px solid #edf1f3;background:white;cursor:pointer; }
.candidate-row:hover,.candidate-row:focus-visible { background:#f5fbf9; }
.candidate-row.selected { background:#eff8f6;box-shadow:inset 3px 0 var(--hire-accent); }
.candidate-person,.candidate-name-line { display:flex;align-items:center;gap:7px;min-width:0;flex-wrap:wrap; }
.candidate-avatar { display:grid;place-items:center;width:38px;height:38px;flex:none;border-radius:50%;overflow:hidden;background:var(--hire-soft);color:var(--hire-accent-dark);font-size:13px; }
.candidate-name { border:0;padding:0;background:none;color:var(--hire-ink);font-weight:650;cursor:pointer; }
.candidate-name:hover { color:var(--hire-accent-dark); }
.degree-inline { padding:2px 7px;border-radius:20px;background:#f0f7f5;color:var(--hire-accent-dark);font-size:11px; }
.candidate-person-info small,.candidate-progress small { display:block;margin-top:3px;color:var(--hire-muted);font-size:11px; }
.candidate-progress { font-size:12px; }
.progress-empty { color:var(--hire-muted); }
.candidate-job-pagination { display:flex;align-items:center;justify-content:flex-end;gap:7px;padding:11px 15px;font-size:12px;color:var(--hire-muted); }
.candidate-job-pagination :deep(.el-select) { width:76px; }
.explain-report { position:sticky;top:12px;display:flex;flex-direction:column;max-height:calc(100dvh - var(--rs-header-height) - 24px);overflow:hidden; }
.report-title { display:flex;justify-content:space-between;gap:9px;padding:14px 16px;border-bottom:1px solid var(--hire-line); }
.report-eyebrow,.report-status { color:var(--hire-accent-dark);font-size:12px; }
.report-title h2 { margin-top:2px;font-size:16px; }
.report-scroll { overflow:auto;padding:14px 16px 17px; }
.evidence-group { display:grid;gap:7px;margin-bottom:14px; }
.evidence-group h3 { font-size:14px; }
.evidence-item { display:grid;gap:4px;padding:9px 10px;border:1px solid var(--hire-line);border-radius:8px;font-size:13px;line-height:1.55; }
.evidence-heading { display:flex;align-items:flex-start;justify-content:space-between;gap:8px; }
.evidence-heading p { margin:0; }
.evidence-item small { color:var(--hire-muted); }
.candidate-pools { display:flex;gap:6px;padding:7px 14px; }
.candidate-pools button,.evidence-jump { background:white;border:1px solid var(--hire-line);border-radius:6px;padding:4px 8px;color:var(--hire-accent-dark);font:inherit;cursor:pointer; }
.candidate-pools button[aria-pressed=true] { background:var(--hire-soft);border-color:var(--hire-accent); }
.candidate-score { color:var(--hire-accent-dark);font-size:18px;font-variant-numeric:tabular-nums; }
.candidate-score span { margin-left:2px;font-size:12px; }
.evidence-meta { display:flex;align-items:center;gap:8px;flex-wrap:wrap; }
.evidence-jump { margin-left:auto;font-size:11px; }
.evidence-block { scroll-margin:8px; }
.evidence-block:focus { outline:2px solid var(--hire-accent);outline-offset:1px; }
.evidence-block h4,.evidence-block p { margin:0; }
.evidence-block p { white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.7; }
.evidence-preview:not(.resume-fullscreen) { height:min(66vh,700px); }
@media(max-width:930px) {
  .candidate-workbench,.candidate-workbench.report-collapsed { grid-template-columns:1fr; }
  .explain-report,.job-side-panel { position:static;max-height:none; }
}
@media(max-width:560px) {
  .candidate-job-pagination { justify-content:flex-start;flex-wrap:wrap; }
}
</style>
