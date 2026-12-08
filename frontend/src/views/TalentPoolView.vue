<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { CalendarOutline, ChevronBackOutline, ChatbubbleEllipsesOutline, PeopleOutline, TrashOutline } from '@vicons/ionicons5'
import { ElButton, ElInput, ElMessage, ElMessageBox, ElPagination } from 'element-plus'
import { dateLabel, degreeLabel, label, resumeTagLabel, targetRoleLabel } from '@/api/hr'
import { useJobFilters } from '@/composables/useJobFilters'
import {
  talentStatusOptions, searchTalent, talentWorkspace, addTalentFollowup, deleteTalentFollowup, removeTalent, downloadTalentArchive,
  scheduleTalentInterview, talentFollowups,
  type InterviewSchedule, type TalentResumeCard, type TalentStatusOption, type TalentFollowup, type TalentInterview, type TalentWorkspace,
} from '@/api/talent'
import { useAuthStore } from '@/stores/auth'
import CandidateFilterMenu from '@/components/CandidateFilterMenu.vue'
import CandidateListCard from '@/components/CandidateListCard.vue'
import ResumeBook from '@/components/ResumeBook.vue'
import InterviewScheduleDialog from '@/components/InterviewScheduleDialog.vue'
import { filterSearchBody, type FilterSelection } from '@/components/ResumeFilters.vue'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const incomingTalent = computed(()=>{
  const id=route.query.talent
  return typeof id==='string' && /^[1-9]\d*$/.test(id) && Number.isSafeInteger(Number(id)) ? Number(id) : undefined
})
const focusTalent = ref(incomingTalent.value)
const statuses = ref<TalentStatusOption[]>([])
const searchQuery = ref('')
const { jobs, departments } = useJobFilters(cause=>{error.value=cause.message})
const available = ref<string[]>([])
const filters = ref<FilterSelection>({})
const filterStatus = ref<string>()
const list = ref<TalentResumeCard[]>([])
const pinned = ref<TalentResumeCard>()
const visibleList = computed(()=>pinned.value && !list.value.some(row=>row.talent_id===pinned.value?.talent_id)
  ? [pinned.value,...list.value] : list.value)
const listScroll = ref<HTMLElement>()
const loading = ref(false)
const error = ref('')
const semanticDegraded = ref(false)
const abilityDegraded = ref(false)
const total = ref(0)
const statusCounts = ref<Record<string,number>>({})
const page = ref(1)
const pageSize = 15
let listRequest = 0

const current = ref<TalentResumeCard>()
const candidate = ref<TalentWorkspace>()
const detailLoading = ref(false)
const detailError = ref('')
const followups = ref<TalentFollowup[]>([])
const nextFollowup = ref<number | null>(null)
const interviews = ref<TalentInterview[]>([])
const timeline = computed(()=>[
  ...interviews.value.map(record=>({kind:'interview' as const,record})),
  ...followups.value.map(record=>({kind:'followup' as const,record})),
].sort((left,right)=>Date.parse(right.record.created_at)-Date.parse(left.record.created_at)))
const mobileDetails = ref(false)
const compactPanel = ref<'resume'|'process'>('resume')
let detailRequest = 0

const noteBody = ref('')
const noteStatus = ref<string>()
const onboardingMonth = ref('')
const currentMonth = () => new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
const customStatus = ref('')
const noteSaving = ref(false)
const talentRemoving = ref(false)
const composer = ref<HTMLElement>()
const canPublish = computed(() => Boolean(noteBody.value.trim() || noteStatus.value)
  && (noteStatus.value !== 'custom' || Boolean(customStatus.value.trim()))
  && (noteStatus.value !== 'hired' || Boolean(onboardingMonth.value &&
    (current.value?.archive_path || onboardingMonth.value<=currentMonth()))))

function statusLabel(code: string, custom?: string | null) {
  if (code === 'custom') return custom || '自定义'
  return statuses.value.find(status=>status.code===code)?.label || (code==='uncontacted' ? '待跟进' : '已有跟进')
}
const statusColor = (code: string) => statuses.value.find(status=>status.code===code)?.color || '#64748b'
const terminalStatus = computed(() => ['pending_onboard','hired','rejected','blacklist'].includes(current.value?.talent_status ?? ''))
const hasInterview = computed(() => Boolean(interviews.value.length || current.value?.talent_status==='interviewing'))
const workflowSteps = computed(() => [
  {label:'跟进', detail:followups.value.length ? '已有记录' : '待记录', state:hasInterview.value || terminalStatus.value ? 'done' : 'active'},
  {label:'面试', detail:interviews.value.length ? `已安排 ${interviews.value.length} 场` : current.value?.talent_status==='interviewing' ? '推进中' : '待安排',
    state:terminalStatus.value ? (hasInterview.value ? 'done' : 'waiting') : hasInterview.value ? 'active' : 'waiting'},
  {label:'结果', detail:terminalStatus.value && current.value ? statusLabel(current.value.talent_status) : '待确认', state:terminalStatus.value ? 'active' : 'waiting'},
])
const basics = computed(() => {
  const row=current.value
  if (!row) return []
  const degree=row.tags.find(item=>item.type==='degree')
  return [
    {label:'来源',value:row.archive_path ? '入职归档' : row.job_id ? row.job_title : '部门简历库'},
    {label:'岗位匹配度',value:row.match_percent != null ? row.match_percent.toFixed(2)+'%' : row.match_pending ? '待评分' : null},
    {label:'求职意向',value:targetRoleLabel(row.target_role)},
    {label:'最高学历',value:degree && (degree.inferred ? resumeTagLabel(degree) : degreeLabel(degree.value))},
    {label:'所在城市',value:row.city},
    {label:'入职月份',value:candidate.value?.onboarded_month?.slice(0,7)},
  ].filter(item=>item.value)
})

async function load() {
  const request = ++listRequest
  const targeted = focusTalent.value
  loading.value = true
  error.value = ''
  semanticDegraded.value = false
  abilityDegraded.value = false
  try {
    const result = await searchTalent({
      ...filterSearchBody(filters.value), semantic_query:searchQuery.value || undefined,
      page:page.value, size:pageSize,
    }, {status:filterStatus.value,enteredMonth:filterStatus.value==='hired' ? undefined : filters.value.enteredMonth,
      onboardedMonth:filters.value.onboardedMonth})
    if (request !== listRequest) return
    total.value = result.total
    semanticDegraded.value = Boolean(result.semantic_degraded)
    abilityDegraded.value = Boolean(result.ability_degraded)
    statusCounts.value = result.counts
    available.value = (result.available_facets || []).filter(facet=>facet!=='salary')
    const lastPage = Math.max(1, Math.ceil(result.total / pageSize))
    if (page.value > lastPage) {
      page.value = lastPage
      return
    }
    list.value = result.items
    if (targeted) {
      let located = result.items.find(row=>row.talent_id===targeted)
      if (!located) {
        const detail = await searchTalent({size:1},{talentId:targeted})
        if (request!==listRequest || focusTalent.value!==targeted) return
        located=detail.items[0]
      }
      pinned.value=located
      if (located) {
        const reveal=current.value?.talent_id!==located.talent_id
        void pick(located,reveal)
        if (reveal) void nextTick(()=>listScroll.value?.querySelector(`[data-talent-id="${located.talent_id}"]`)?.scrollIntoView({block:'nearest'}))
        return
      }
      error.value='该人才记录不存在或超出当前可见范围'
    }
    const row = result.items.find(row=>row.talent_id===current.value?.talent_id) || result.items[0]
    if (row) void pick(row, false)
    else {current.value=undefined; mobileDetails.value=false; detailRequest++}
  } catch (cause) {
    if (request === listRequest) error.value = (cause as Error).message
  } finally {
    if (request === listRequest) loading.value = false
  }
}
function refreshFilters() {
  listScroll.value?.scrollTo({top:0})
  if (page.value===1) void load()
  else page.value=1
}
function clearFocusTalent() {
  focusTalent.value=undefined
  pinned.value=undefined
}
watch(incomingTalent,id=>{
  clearFocusTalent()
  focusTalent.value=id
  if (id) {
    filters.value={}
    searchQuery.value=''
    filterStatus.value=undefined
  }
  refreshFilters()
})
watch(page,()=>{
  listScroll.value?.scrollTo({top:0})
  void load()
})
function applyFilters(values: FilterSelection) {
  clearFocusTalent()
  filters.value = values
  refreshFilters()
}
function searchCandidates(query: string) {
  clearFocusTalent()
  searchQuery.value = query
  refreshFilters()
}
function toggleStatus(code?: string) {
  clearFocusTalent()
  filterStatus.value = filterStatus.value === code ? undefined : code
  filters.value = filterStatus.value==='hired' ? {...filters.value,enteredMonth:undefined}
    : {...filters.value,onboardedMonth:undefined}
  refreshFilters()
}

function selectTalent(row:TalentResumeCard) {
  if (focusTalent.value!==row.talent_id) clearFocusTalent()
  void pick(row)
}

async function removeCurrentTalent() {
  const selected = current.value
  if (!selected || talentRemoving.value) return
  talentRemoving.value = true
  try {
    const name = selected.name || '申请 #' + selected.id
    await ElMessageBox.confirm(`将「${name}」移出人才库？简历、跟进和面试记录会保留。`, '移出人才库', {
      type:'warning', confirmButtonText:'移出', cancelButtonText:'取消',
    })
    await removeTalent(selected.talent_id)
    if (pinned.value?.talent_id===selected.talent_id) clearFocusTalent()
    list.value = list.value.filter(row=>row.talent_id!==selected.talent_id)
    if (current.value?.talent_id===selected.talent_id) {
      current.value=undefined
      mobileDetails.value=false
      detailRequest++
    }
    ElMessage.success('已移出人才库')
    if (incomingTalent.value===selected.talent_id) {
      await router.replace({query:{...route.query,talent:undefined}})
    } else refreshFilters()
  } catch (cause) {
    if (cause!=='cancel' && cause!=='close') ElMessage.error((cause as Error).message)
  } finally {
    talentRemoving.value = false
  }
}

async function pick(row: TalentResumeCard, reveal = true) {
  if (reveal) {
    mobileDetails.value = true
    compactPanel.value = 'resume'
  }
  const unchanged = current.value?.talent_id === row.talent_id && current.value.version_id === row.version_id
    && current.value.job_id === row.job_id && current.value.workflow_version === row.workflow_version
  current.value = row
  if (unchanged && (candidate.value || detailLoading.value)) return
  const request = ++detailRequest
  candidate.value = undefined
  noteBody.value = ''
  noteStatus.value = undefined
  onboardingMonth.value = ''
  customStatus.value = ''
  followups.value = []
  interviews.value = []
  nextFollowup.value = null
  detailError.value = ''
  detailLoading.value = true
  try {
    const data = await talentWorkspace(row.talent_id)
    if (request !== detailRequest) return
    candidate.value = data
    interviews.value = data.interviews
    followups.value = data.followups.items
    nextFollowup.value = data.followups.next
  } catch (cause) {
    if (request === detailRequest) detailError.value = (cause as Error).message
  } finally {
    if (request === detailRequest) detailLoading.value = false
  }
}

async function openArchiveOriginal() {
  if(!current.value?.archive_path) return
  try {
    await downloadTalentArchive(current.value.talent_id)
  } catch(error) {
    detailError.value=(error as Error).message
  }
}

async function goToComposer() {
  compactPanel.value = 'process'
  await nextTick()
  composer.value?.scrollIntoView({block:'nearest'})
  composer.value?.querySelector('textarea')?.focus()
}

function selectNoteStatus(status:string) {
  noteStatus.value = noteStatus.value===status ? undefined : status
  onboardingMonth.value = noteStatus.value==='hired' ? candidate.value?.onboarded_month?.slice(0,7) || '' : ''
}

async function publishNote() {
  const id = current.value?.talent_id
  if (!id || !canPublish.value || noteSaving.value || detailLoading.value) return
  noteSaving.value = true
  detailError.value = ''
  try {
    const record = await addTalentFollowup(id, {
      content:noteBody.value.trim(),status:noteStatus.value,
      status_label:noteStatus.value==='custom' ? customStatus.value.trim() : undefined,
      onboarded_month:noteStatus.value==='hired' ? onboardingMonth.value : undefined,
    })
    if (current.value?.talent_id===id) {
      followups.value.unshift(record)
      if (record.status) current.value.talent_status = record.status
      current.value.talent_status_label = record.status_label
      if (candidate.value) candidate.value.onboarded_month = record.onboarded_month
      noteBody.value = ''
      noteStatus.value = undefined
      onboardingMonth.value = ''
      customStatus.value = ''
    }
    ElMessage.success('跟进已保存')
    void load()
  } catch (cause) {
    if (current.value?.talent_id===id) detailError.value = (cause as Error).message
  } finally {
    noteSaving.value = false
  }
}

async function moreFollowups() {
  const id = current.value?.talent_id
  if (!id || nextFollowup.value===null || detailLoading.value) return
  detailLoading.value = true
  try {
    const result = await talentFollowups(id,nextFollowup.value)
    if (current.value?.talent_id===id) {
      followups.value.push(...result.items)
      nextFollowup.value = result.next
    }
  } catch (cause) {
    if (current.value?.talent_id===id) detailError.value = (cause as Error).message
  } finally {
    if (current.value?.talent_id===id) detailLoading.value = false
  }
}

async function removeFollowup(note: TalentFollowup) {
  const id = current.value?.talent_id
  if (!id) return
  try {
    await deleteTalentFollowup(id,note.id)
    if (current.value?.talent_id===id) followups.value = followups.value.filter(record=>record.id!==note.id)
    ElMessage.success('跟进已删除')
  } catch (cause) {
    if (current.value?.talent_id===id) detailError.value = (cause as Error).message
  }
}

const interviewOpen = ref(false)
const interviewSaving = ref(false)
const interviewError = ref('')
const lastInterview = computed(()=>interviews.value[interviews.value.length-1])
let interviewTalent:number|undefined
function openInterview() {
  interviewTalent=current.value?.talent_id
  interviewError.value = ''
  interviewOpen.value = true
}
async function saveInterview(values:InterviewSchedule) {
  const id = interviewTalent
  if (!id || interviewSaving.value) return
  interviewSaving.value = true
  interviewError.value = ''
  try {
    const saved = await scheduleTalentInterview(id,values)
    interviewOpen.value = false
    if (current.value?.talent_id===id) {
      current.value.talent_status = 'interviewing'
      current.value.talent_status_label = null
      interviews.value.push(saved)
      if (candidate.value) candidate.value.onboarded_month = null
    }
    ElMessage.success('面试已安排')
    void load()
  } catch (cause) {
    const message = (cause as Error).message
    if (interviewOpen.value) interviewError.value = message
    else if (current.value?.talent_id===id) detailError.value = message
  } finally {
    interviewSaving.value = false
  }
}

onMounted(() => {
  void load()
  talentStatusOptions().then(result=>{statuses.value=result}).catch(cause=>{error.value=(cause as Error).message})
})
onBeforeUnmount(()=>{listRequest++;detailRequest++})
</script>

<template>
  <main class="hire-page talent-page">
    <div class="talent-workspace hire-surface" :class="{'mobile-details':mobileDetails && current}">
      <header class="talent-workspace-header">
        <div class="hire-heading talent-heading">
          <div><h1>人才管理</h1><p>跟进候选人和面试安排</p></div>
        </div>
        <section class="talent-board" aria-label="按跟进状态筛选">
          <button v-for="item in statuses" :key="item.code" type="button" class="board-stat"
            :style="{'--stat-color':item.color}" :aria-pressed="filterStatus===item.code" @click="toggleStatus(item.code)">
            <i aria-hidden="true"></i><span>{{ statusLabel(item.code) }}</span><strong>{{ statusCounts[item.code] ?? 0 }}</strong>
          </button>
        </section>
        <p v-if="error" class="hire-error" role="alert">{{ error }} <button type="button" class="hire-inline-button" @click="load">重试</button></p>
        <p v-else-if="semanticDegraded" class="hire-error" role="status">向量搜索暂不可用，当前为关键词结果。 <button type="button" class="hire-inline-button" @click="load">重试</button></p>
        <p v-else-if="abilityDegraded" class="hire-muted" role="status">部分简历暂按 BM25 文本相关度匹配。 <button type="button" class="hire-inline-button" @click="load">刷新</button></p>

      </header>
      <aside class="talent-aside" aria-label="人才列表">
        <header class="talent-toolbar">
          <strong>候选人</strong>
          <CandidateFilterMenu title="筛选人才" :selected="filters" :available="available" :search-query="searchQuery"
            :jobs="jobs" :requires-department="auth.isSuperAdmin" :departments="auth.isSuperAdmin ? departments : []"
            :show-entered-month="filterStatus!=='hired'" :show-onboarded-month="auth.isSuperAdmin && filterStatus==='hired'"
            @apply="applyFilters" @search="searchCandidates"/>
        </header>
        <div ref="listScroll" class="talent-list" :aria-busy="loading">
          <CandidateListCard v-for="row in visibleList" :key="row.talent_id" :row="row" appearance="talent" :active="row.talent_id===current?.talent_id"
            :data-talent-id="row.talent_id" :status-label="statusLabel(row.talent_status,row.talent_status_label)" :status-color="statusColor(row.talent_status)" @select="selectTalent(row)"/>
          <p v-if="!visibleList.length" class="hire-empty">{{ loading ? '正在加载人才…' : '没有符合条件的人才' }}</p>
        </div>
        <footer class="talent-pagination"><span>共 {{ total }} 位</span>
          <ElPagination v-model:current-page="page" :page-size="pageSize" :total="total" layout="prev, pager, next" :pager-count="5" size="small"/>
        </footer>
      </aside>

      <section v-if="current" class="talent-detail" aria-label="人才详情">
        <div class="talent-detail-grid" :class="{'compact-preview':compactPanel==='resume'}">
          <div class="talent-context">
            <header class="talent-context-header">
              <button type="button" class="talent-mobile-back" aria-label="返回人才列表" @click="mobileDetails=false"><ChevronBackOutline/></button>
              <span class="talent-initial" aria-hidden="true">{{ current.name?.slice(0,2) || '简历' }}</span>
              <div class="talent-identity"><h2>{{ current.name || (current.archive_path ? '入职归档' : '申请 #'+current.id) }}</h2>
                <span class="talent-status" :style="{'--status-color':statusColor(current.talent_status)}">{{ statusLabel(current.talent_status,current.talent_status_label) }}</span>
                <p class="talent-role">{{ current.archive_path ? '入职归档' : current.job_id ? current.job_title : targetRoleLabel(current.target_role) || '部门简历库' }}</p>
              </div>
              <div class="talent-context-actions">
                <ElButton v-if="current.talent_status!=='hired'" type="primary" :icon="CalendarOutline" @click="openInterview">安排面试</ElButton>
                <ElButton :icon="ChatbubbleEllipsesOutline" @click="goToComposer">写跟进</ElButton>
                <ElButton type="danger" plain :loading="talentRemoving" @click="removeCurrentTalent">移出人才库</ElButton>
              </div>
              <nav class="talent-compact-tabs" aria-label="人才详情内容">
                <button type="button" :aria-pressed="compactPanel==='resume'" @click="compactPanel='resume'">简历原文</button>
                <button type="button" :aria-pressed="compactPanel==='process'" @click="compactPanel='process'">面试与跟进</button>
              </nav>
            </header>

            <div class="talent-context-scroll">
              <p v-if="detailError" class="hire-error" role="alert">{{ detailError }}</p>
              <section class="talent-block talent-process" aria-label="面试流程">
                <h3>面试流程</h3>
                <ol class="talent-steps">
                  <li v-for="step in workflowSteps" :key="step.label" :data-state="step.state" :aria-current="step.state==='active' ? 'step' : undefined">
                    <strong>{{ step.label }}</strong><span>{{ step.detail }}</span>
                  </li>
                </ol>
                <p v-if="candidate?.rounds.length" class="talent-rounds"><span>岗位轮次</span>{{ candidate.rounds.map(round=>round.name).join(' → ') }}</p>
              </section>

              <section class="talent-block" aria-label="基本信息">
                <h3>基本信息</h3>
                <dl class="talent-basics"><div v-for="item in basics" :key="item.label"><dt>{{ item.label }}</dt><dd>{{ item.value }}</dd></div></dl>
              </section>

              <section class="talent-block" aria-label="跟进记录">
                <h3>跟进记录</h3>
                <ul v-if="timeline.length" class="followup-list">
                  <li v-for="item in timeline" :key="item.kind+'-'+item.record.id">
                    <template v-if="item.kind==='interview'">
                      <div class="followup-meta"><strong>安排面试</strong>
                        <span>记录于 <time :datetime="item.record.created_at">{{ dateLabel(item.record.created_at) }}</time></span>
                      </div>
                      <p class="followup-interview-time">面试时间 <time :datetime="item.record.scheduled_at">{{ dateLabel(item.record.scheduled_at) }}</time></p>
                      <p v-if="item.record.note">{{ item.record.note }}</p>
                    </template>
                    <template v-else>
                      <div class="followup-meta"><strong>{{ item.record.author_name }}</strong>
                        <span>跟进于 <time :datetime="item.record.created_at">{{ dateLabel(item.record.created_at) }}</time></span>
                        <button v-if="auth.isSuperAdmin || item.record.author_id===auth.session?.userId" type="button" class="followup-delete"
                          title="删除跟进" aria-label="删除跟进" @click="removeFollowup(item.record)"><TrashOutline/></button>
                      </div>
                      <p>{{ item.record.body }}</p>
                      <span v-if="item.record.status" class="talent-status" :style="{'--status-color':statusColor(item.record.status)}">{{ statusLabel(item.record.status,item.record.status_label) }}</span>
                    </template>
                  </li>
                </ul>
                <p v-else class="talent-muted">{{ detailLoading ? '正在加载跟进记录…' : '暂无跟进记录' }}</p>
                <ElButton v-if="nextFollowup!==null" size="small" :loading="detailLoading" @click="moreFollowups">加载更早记录</ElButton>
                <div ref="composer" class="note-composer">
                  <div class="note-statuses" role="group" aria-label="跟进状态">
                    <button v-for="option in statuses" :key="option.code" type="button"
                      :style="{'--stat-color':option.color}" :aria-pressed="noteStatus===option.code"
                      :disabled="noteSaving || option.code==='hired' && !['pending_onboard','hired'].includes(current.talent_status)"
                      :title="option.code==='hired' ? '实际入职后确认' : option.code==='pending_onboard' ? '面试通过后设为待入职' : undefined"
                      @click="selectNoteStatus(option.code)">{{ statusLabel(option.code) }}</button>
                  </div>
                  <ElInput v-if="noteStatus==='custom'" v-model="customStatus" maxlength="40" aria-label="自定义状态" placeholder="输入自定义状态"/>
                  <label v-if="noteStatus==='hired'" class="note-onboarding">实际入职月份
                    <input v-model="onboardingMonth" type="month" min="1000-01" :max="currentMonth()" :disabled="Boolean(current.archive_path)"/>
                  </label>
                  <ElInput v-model="noteBody" type="textarea" :rows="2" maxlength="1000" aria-label="跟进内容"
                    placeholder="输入跟进内容" @keydown.ctrl.enter.prevent="publishNote" @keydown.meta.enter.prevent="publishNote"/>
                  <div class="note-actions">
                    <ElButton type="primary" :loading="noteSaving" :disabled="!canPublish || detailLoading" @click="publishNote">保存跟进</ElButton>
                  </div>
                </div>
              </section>
            </div>
          </div>
          <section v-if="current.archive_path" class="talent-reader talent-block" aria-label="归档简历">
            <h3>归档简历</h3><p class="hire-muted">{{ current.archive_path }}</p>
            <ElButton @click="openArchiveOriginal">下载原件</ElButton>
          </section>
          <ResumeBook v-else class="talent-reader" :resume="current" :pdf-original="candidate?.version_id===current.version_id && candidate?.original_mime_type==='application/pdf'" embedded/>
        </div>
      </section>
      <section v-else class="talent-empty"><PeopleOutline aria-hidden="true"/><h2>暂无候选人</h2><p>可以从简历管理将候选人放入人才库。</p></section>
    </div>

    <InterviewScheduleDialog v-model="interviewOpen" :saving="interviewSaving" :error="interviewError"
      :previous="lastInterview?.scheduled_at" @submit="saveInterview"/>
  </main>
</template>

<style scoped>
.talent-page {
  --talent-list-bg:#edf2f8;
  --talent-list-toolbar:#f8fafc;
  --talent-detail-bg:#f7f4ea;
  --talent-paper:#fffdf8;
  --talent-preview-bg:#e7eeeb;
  --talent-preview-toolbar:#f3f7f5;
  --talent-divider:#cfd9df;
  --talent-line:#e0dcd0;
  --talent-green:#24594d;
  --talent-green-soft:#e6f0ea;
  --talent-green-border:#7da697;
  --talent-muted:#4e6264;
  container:talent-page / inline-size;
  height:100%;min-height:0;padding:0;display:flex;flex-direction:column;
}
.talent-heading {margin:0;padding:12px 16px}
.talent-workspace-header {grid-area:1 / 1 / 2 / 3;min-width:0;z-index:1;background:#fff;border-bottom:1px solid var(--talent-divider)}
.talent-workspace-header > :is(.hire-error,.hire-muted) {margin:0 10px 8px}
.talent-board {display:flex;flex-wrap:wrap;gap:7px;padding:2px 10px 8px}
.board-stat {display:flex;align-items:center;gap:7px;min-height:31px;padding:5px 9px;white-space:nowrap;border:1px solid var(--talent-divider);border-radius:9px;background:white;color:#3e5265;cursor:pointer;font:inherit;font-size:12px;transition:background var(--rs-motion-fast),border-color var(--rs-motion-fast)}
.board-stat:hover {background:var(--talent-list-toolbar);border-color:#94a9b5}
.board-stat[aria-pressed=true] {background:var(--talent-green-soft);border-color:var(--talent-green-border);color:var(--talent-green);font-weight:700}
.board-stat i {width:7px;height:7px;border-radius:50%;background:var(--stat-color)}
.board-stat strong {margin-inline-start:auto;font-variant-numeric:tabular-nums;color:#2c4256;font-size:13px}
.board-stat:focus-visible {outline-offset:-2px}
.talent-workspace {flex:1;min-height:0;display:grid;grid-template-columns:minmax(220px,26%) minmax(265px,31%) minmax(0,1fr);grid-template-rows:auto minmax(0,1fr) auto;overflow:hidden;border:0;border-radius:0;box-shadow:none}
.talent-aside,.talent-detail {display:grid;min-width:0;min-height:0}
.talent-detail {grid-template-rows:subgrid}
.talent-aside {grid-column:1;grid-row:2/-1;grid-template:min-content minmax(0,1fr) auto / minmax(0,1fr);border-right:1px solid var(--talent-divider);background:var(--talent-list-toolbar)}
.talent-toolbar {display:flex;align-items:center;gap:8px;min-width:0;padding:9px 10px;border-bottom:1px solid var(--talent-divider)}
.talent-toolbar>strong {white-space:nowrap;font-size:13px}
.talent-toolbar :deep(.candidate-search) {flex:1}
.talent-pagination>span {font-size:12px;color:var(--hire-muted)}
.talent-pagination>.el-pagination {margin-inline-start:auto}
.talent-pagination {display:flex;align-items:center;gap:8px;flex-wrap:wrap;border-top:1px solid var(--talent-divider);padding:9px 10px}
.talent-list {display:grid;align-content:start;gap:8px;padding:10px;overflow:auto;scrollbar-width:thin;background:var(--talent-list-bg)}
.talent-list :deep(.workbench-card--talent) {--card-accent:var(--talent-green);--card-tint:var(--talent-green-soft);border-color:var(--talent-divider)}
.talent-list :deep(.workbench-card--talent:hover) {border-color:var(--talent-green-border)}
.talent-list :deep(.workbench-card--talent[aria-current=true]) {
  background:var(--talent-green-soft);border-color:var(--talent-green-border);
  box-shadow:inset 0 0 0 1px var(--talent-green-border);
}
.talent-detail,.talent-detail-grid {grid-row:1/-1;grid-template-columns:subgrid}
.talent-detail {grid-column:2/-1}
.talent-detail-grid {display:grid;grid-column:1/-1;grid-template-rows:subgrid;min-height:0}
.talent-context {grid-column:1;grid-row:2/-1;min-width:0;min-height:0;display:flex;flex-direction:column;background:var(--talent-detail-bg)}
.talent-context-header {display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:9px 10px;padding:14px 16px;background:var(--talent-paper);border-bottom:1px solid var(--talent-line)}
.talent-initial {display:grid;place-items:center;width:42px;height:42px;border-radius:50%;background:var(--talent-green-soft);color:var(--talent-green);font-size:14px;font-weight:700}
.talent-identity {display:flex;align-items:center;flex-wrap:wrap;gap:3px 9px;min-width:0}
.talent-identity h2 {font-size:19px;color:var(--talent-green);overflow-wrap:anywhere}
.talent-role {flex-basis:100%;color:var(--talent-muted);font-size:12px;overflow-wrap:anywhere}
.talent-status {display:inline-block;width:fit-content;max-width:100%;overflow-wrap:anywhere;padding:2px 7px;border-radius:5px;background:color-mix(in srgb,var(--status-color) 9%,white);color:var(--status-color);font-size:11px;font-weight:650}
.talent-status,.note-statuses button,.talent-list :deep(.workbench-card-status) {color:color-mix(in srgb,var(--status-color,var(--stat-color)) 76%,#23383c)}
.talent-context-actions {grid-column:1/-1;display:flex;flex-wrap:wrap;gap:7px}
.talent-context-actions .el-button {margin:0}
.talent-context :deep(.el-button--primary) {--el-button-bg-color:var(--talent-green);--el-button-border-color:var(--talent-green);--el-button-hover-bg-color:#32614f;--el-button-hover-border-color:#32614f;--el-button-active-bg-color:#1a372d}
.talent-context-scroll {flex:1;min-height:0;overflow:auto;padding:13px;scrollbar-width:thin;background:var(--talent-detail-bg)}
.talent-block {padding:12px;border-radius:10px;background:var(--talent-paper);border:1px solid var(--talent-line);margin-bottom:10px}
.talent-block h3 {font-size:14px;margin-bottom:9px}
.talent-process {background:#edf3ec;border-color:#d4e1d7}
.talent-process h3 {color:var(--talent-green)}
.talent-steps {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:5px;padding:0;margin:8px 0;list-style:none}
.talent-steps li {display:grid;gap:3px;align-content:start;min-width:0;padding:7px 6px;border:1px solid var(--talent-line);border-radius:7px;background:#fffdf8;color:#526255;font-size:11px;overflow-wrap:anywhere}
.talent-steps strong {font-size:12px;color:var(--talent-green)}
.talent-steps li[data-state=active] {border-color:#7a9c84;background:#f3f7ee}
.talent-steps li[data-state=done] {background:#e3ebdd}
.talent-rounds,.talent-muted {color:var(--talent-muted);font-size:12px;line-height:1.55;margin-top:5px;overflow-wrap:anywhere}
.talent-rounds>span {font-weight:650;margin-right:6px}
.followup-list {display:grid;padding:0;margin:10px 0 12px;list-style:none}
.talent-basics {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px;margin:0}
.talent-basics dt {font-size:12px;color:var(--hire-muted)}
.talent-basics dd {margin:2px 0 0;font-size:13px;font-weight:650;overflow-wrap:anywhere}
.note-composer {display:grid;gap:8px}
.note-composer {padding:10px;border:1px solid var(--talent-line);border-radius:7px;background:#f6f8f1}
.note-statuses {display:flex;flex-wrap:wrap;gap:6px}
.note-statuses button {padding:4px 7px;border:1px solid var(--talent-line);border-radius:6px;background:var(--talent-paper);font:inherit;font-size:12px;cursor:pointer}
.note-statuses button:hover,.note-statuses button[aria-pressed=true] {border-color:var(--stat-color);background:color-mix(in srgb,var(--stat-color) 12%,white)}
.note-statuses button[aria-pressed=true] {font-weight:700}
.note-statuses button:disabled {opacity:.55;cursor:default}
.note-onboarding {display:grid;gap:5px;color:var(--talent-green);font-size:12px}
.note-onboarding input {min-width:0;width:100%;padding:5px 8px;border:1px solid var(--talent-line);border-radius:6px;color:inherit;background:#fffdf8;font:inherit}
.note-actions {display:flex;justify-content:flex-end}
.followup-list {gap:0;margin-inline-start:6px}
.followup-list li {position:relative;padding:4px 2px 15px 15px;border-left:1px solid #c6d4c8}
.followup-list li:last-child {padding-bottom:5px}
.followup-list li::before {content:'';position:absolute;top:8px;left:-4px;width:7px;height:7px;border-radius:50%;background:#47765f}
.followup-meta {display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px}
.followup-meta time {font-size:11px;color:#526255;font-variant-numeric:tabular-nums}
.followup-meta>span {color:#526255;font-size:11px}
.followup-list .followup-interview-time {font-weight:700;color:var(--talent-green)}
.followup-list p {margin:5px 0;font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}
.followup-delete {display:grid;place-items:center;width:23px;height:23px;margin-left:auto;border:0;border-radius:5px;color:#a32845;background:transparent;cursor:pointer}
.followup-delete:hover {background:#fae9ed}.followup-delete svg {width:15px;height:15px}
.talent-block>.el-button {margin-top:9px}
.talent-reader:not(.resume-fullscreen) {grid-column:2;grid-row:1/-1;min-height:0;border:0;border-left:1px solid var(--talent-divider);border-radius:0;box-shadow:none;background:var(--talent-preview-bg)}
.talent-reader:not(.resume-fullscreen) :deep(header),.talent-reader:not(.resume-fullscreen) :deep(footer) {background:var(--talent-preview-toolbar);border-color:var(--talent-divider)}
.talent-empty {grid-column:2/-1;grid-row:2/-1;display:grid;align-content:center;justify-items:center;padding:16px;gap:8px;text-align:center;color:var(--talent-muted);background:var(--talent-list-toolbar)}
.talent-empty svg {width:34px;height:34px;color:#537399}.talent-empty h2 {font-size:16px;color:var(--hire-ink)}.talent-empty p {font-size:13px}
.talent-compact-tabs,.talent-mobile-back {display:none}
@container talent-page (max-width:820px) {
  .talent-workspace {grid-template-columns:minmax(220px,26%) minmax(0,1fr)}
  .talent-workspace-header {grid-column:1;border-right:1px solid var(--talent-divider)}
  .talent-empty {grid-row:1/-1}
  .talent-detail-grid {grid-template-columns:minmax(0,1fr);grid-template-rows:auto minmax(0,1fr)}
  .talent-context {display:contents}
  .talent-reader:not(.resume-fullscreen),.talent-context-scroll {grid-column:1;grid-row:2}
  .talent-compact-tabs {display:flex;grid-column:1/-1;gap:5px}
  .talent-compact-tabs button {padding:6px 9px;border:0;border-radius:6px;background:transparent;color:#4b6177;cursor:pointer;font:inherit;font-size:12px}
  .talent-compact-tabs button[aria-pressed=true] {background:var(--talent-green-soft);color:var(--talent-green);font-weight:650}
  .talent-detail-grid:not(.compact-preview) .talent-reader:not(.resume-fullscreen),.compact-preview .talent-context-scroll {display:none}
}
@media(max-width:710px) {
  .talent-workspace {grid-template-columns:minmax(0,1fr)}
  .talent-workspace .talent-detail,.talent-workspace .talent-empty,.talent-workspace.mobile-details :is(.talent-workspace-header,.talent-aside) {display:none}
  .talent-workspace.mobile-details .talent-detail {display:grid;grid-column:1}
  .talent-context-header {grid-template-columns:auto auto minmax(0,1fr)}
  .talent-mobile-back {display:grid;place-items:center;width:29px;height:29px;padding:6px;border:1px solid #dce5ef;border-radius:6px;background:white;color:#355b87;cursor:pointer}
}
</style>
