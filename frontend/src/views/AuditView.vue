<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RefreshOutline, SearchOutline } from '@vicons/ionicons5'
import { ElButton, ElDatePicker, ElInput, ElOption, ElPagination, ElSelect } from 'element-plus'
import { api } from '@/api/client'
import { dateLabel } from '@/api/hr'

interface AuditEvent {
  id: number
  actor: string | null
  actor_id: number | null
  action: string
  target_type: string
  target_id: string
  result: string
  created_at: string
  operation_value: string | null
}
interface AuditPage { items: AuditEvent[]; total: number; actions: string[] }

const actionNames: Record<string,string> = {
  login:'登录系统', logout:'退出系统', auth_fail:'登录校验失败',
  user_create:'创建账号', user_delete:'删除账号', user_status_change:'修改账号状态', profile_update:'更新个人资料',
  permission_grant:'授予部门权限', permission_revoke:'撤销部门权限', recruitment_account_scope_changed:'调整招聘账号权限',
  department_create:'创建部门', company_create:'创建公司', department_company:'调整部门归属',
  resume_import:'导入简历', resume_share_import:'从共享目录导入简历',
  ftp_catalog_synced:'同步 FTP 数据', ftp_folder_created:'新建 FTP 目录', ftp_resume_uploaded:'上传简历到 FTP',
  ftp_archive_resume_uploaded:'导入入职归档简历', resume_hq_archive_import:'导入总部历史简历',
  resume_batch_reconstruction_import:'导入批量重建简历', resume_hq_candidate_suggestion:'导入待关联简历',
  resume_reparse:'重新解析简历', resume_gender_backfill:'补录简历性别字段', view_resume_detail:'查看简历详情',
  view_resume_preview:'预览简历', view_original_pdf:'查看简历原件', download_original:'下载简历原件',
  ftp_resume_layout_updated:'更新 FTP 简历版式',
  original_grant:'授权查看简历原件', view_job_candidate_evidence:'查看岗位匹配详情', recruiting_match:'分析岗位匹配',
  field_review:'复核简历字段', application_purge:'清理简历申请', application_transfer:'调剂候选人',
  application_hq_consolidation:'归集总部简历申请', recruitment_stage_change:'调整招聘阶段', recruiting_followup:'记录招聘跟进',
  talent_add:'加入人才库', talent_status:'更新人才状态', talent_followup:'记录人才跟进',
  talent_followup_delete:'删除人才跟进', talent_interview:'安排面试',
  job_import_requested:'提交岗位文件解析', job_write:'保存岗位资料', job_directory_import:'导入岗位',
  job_department_reclassified:'调整岗位部门', job_directory_visibility:'调整岗位可见性',
  job_hq_consolidation:'归集总部岗位', job_hq_generated_jd:'生成岗位说明',
  job_hq_provisional_created:'创建待确认岗位', job_jd_reviewed_rewrite:'更新已审核的岗位说明',
  capability_tag_created:'创建能力标签', school_filter_policy:'更新院校筛选配置',
  field_usage_policy_change:'更新字段使用权限', field_register:'登记字段',
  integration_config:'配置集成账号', integration_rate_limited:'集成请求限流', file_cleanup:'清理文件',
}
const objects: Record<string,string> = {
  application:'简历申请', talent:'人才', job:'岗位', user:'账号', department:'部门', company:'公司',
  field:'字段', integration_client:'集成账号', capability_group:'能力标签', storage:'存储', dataset:'数据集',
  job_import:'岗位解析任务',
}
const values: Record<string,string> = {
  uncontacted:'待跟进', interviewing:'推进中', pending_onboard:'待入职', hired:'已入职', rejected:'淘汰', blacklist:'黑名单',
  custom:'自定义', active:'启用', disabled:'停用', review:'待审核', progress:'推进中', interview:'面试',
}
const resultNames: Record<string,string> = {
  ok:'成功', denied:'拒绝', no_scope:'权限不足', failed:'失败', error:'失败',
}

const items = ref<AuditEvent[]>([])
const actions = ref<string[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 25
const loading = ref(false)
const error = ref('')
const actor = ref('')
const action = ref('')
const dates = ref<[string,string] | null>(null)
let applied = new URLSearchParams()
let requestId = 0

function actionName(value:string) { return actionNames[value] ?? value }
function objectName(event:AuditEvent) {
  const type = objects[event.target_type] ?? event.target_type
  return /^\d+$/.test(event.target_id) ? type + ' #' + event.target_id : type + ' · ' + event.target_id
}
function operator(event:AuditEvent) {
  return event.actor || (event.actor_id ? '账号 #' + event.actor_id : event.action==='auth_fail' ? '未登录用户' : '系统 / 集成账号')
}
function operationValue(event:AuditEvent) {
  const value = event.operation_value
  if (!value) return ''
  if (event.action==='talent_interview' && Number.isFinite(Date.parse(value))) return dateLabel(value)
  return values[value] ?? value
}
async function load() {
  const id = ++requestId
  loading.value = true
  error.value = ''
  try {
    const params = new URLSearchParams(applied)
    params.set('limit',String(pageSize))
    params.set('offset',String((page.value-1)*pageSize))
    const response = await api.get<AuditPage>('/admin/audit?' + params)
    if (id!==requestId) return
    items.value = response.items
    total.value = response.total
    actions.value = response.actions
  } catch (cause) {
    if (id===requestId) error.value = (cause as Error).message
  } finally {
    if (id===requestId) loading.value = false
  }
}
function apply() {
  applied = new URLSearchParams()
  if (actor.value.trim()) applied.set('actor',actor.value.trim())
  if (action.value) applied.set('action',action.value)
  if (dates.value) {
    applied.set('start_date',dates.value[0])
    applied.set('end_date',dates.value[1])
  }
  if (page.value===1) void load()
  else page.value=1
}
function reset() {
  actor.value=''
  action.value=''
  dates.value=null
  apply()
}
watch(page,()=>void load())
onMounted(()=>void load())
onBeforeUnmount(()=>{requestId++})
</script>

<template>
  <main class="hire-page audit-page">
    <header class="hire-heading">
      <div><h1>操作日志</h1><p>查看系统访问、招聘操作和权限变更记录</p></div>
      <ElButton :icon="RefreshOutline" :loading="loading" @click="load">刷新日志</ElButton>
    </header>

    <section class="hire-surface audit-surface" aria-label="审计记录">
      <form class="audit-filters" aria-label="筛选日志" @submit.prevent="apply">
        <label>操作人
          <ElInput v-model="actor" placeholder="搜索姓名" aria-label="操作人" :maxlength="80" :prefix-icon="SearchOutline" clearable/>
        </label>
        <label>操作类型
          <ElSelect v-model="action" placeholder="全部操作" aria-label="操作类型" filterable clearable>
            <ElOption v-for="code in actions" :key="code" :label="actionName(code)" :value="code"/>
          </ElSelect>
        </label>
        <label>日期范围
          <ElDatePicker v-model="dates" type="daterange" value-format="YYYY-MM-DD" start-placeholder="开始日期"
            end-placeholder="结束日期" range-separator="至" aria-label="日期范围" :editable="false"/>
        </label>
        <div class="audit-filter-actions">
          <ElButton type="primary" native-type="submit">查询</ElButton>
          <ElButton @click="reset">重置</ElButton>
        </div>
      </form>
      <div class="audit-count"><span>共 <strong>{{ total.toLocaleString('zh-CN') }}</strong> 条记录</span><span>北京时间</span></div>
      <p v-if="error" class="hire-error" role="alert">{{ error }} <button type="button" class="hire-inline-button" @click="load">重试</button></p>
      <div class="audit-table-wrap" :aria-busy="loading">
        <table class="audit-table" aria-label="操作日志列表">
          <thead><tr><th scope="col">操作时间</th><th scope="col">操作人</th><th scope="col">操作</th><th scope="col">操作对象</th><th scope="col">结果</th></tr></thead>
          <tbody>
            <tr v-for="event in items" :key="event.id">
              <td class="audit-time"><time :datetime="event.created_at">{{ dateLabel(event.created_at) }}</time></td>
              <td><strong class="audit-actor">{{ operator(event) }}</strong></td>
              <td class="audit-operation">
                <strong :title="event.action">{{ actionName(event.action) }}</strong>
                <small v-if="operationValue(event)">{{ operationValue(event) }}</small>
              </td>
              <td class="audit-target"><span :title="objectName(event)">{{ objectName(event) }}</span></td>
              <td><span class="audit-result" :data-result="event.result">{{ resultNames[event.result] ?? event.result }}</span></td>
            </tr>
            <tr v-if="!items.length && !error"><td colspan="5" class="hire-empty">{{ loading ? '正在读取日志…' : '没有符合条件的日志' }}</td></tr>
          </tbody>
        </table>
      </div>
      <footer class="audit-footer">
        <ElPagination v-model:current-page="page" :total="total" :page-size="pageSize" layout="prev, pager, next" :pager-count="5" size="small"/>
      </footer>
    </section>
  </main>
</template>

<style scoped>
.audit-page {height:100%;display:flex;flex-direction:column}
.audit-page .hire-heading,.audit-filters,.audit-count,.audit-footer {flex:none}
.audit-page .hire-heading p {line-height:1.6}
.audit-surface {flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden}
.audit-filters {display:flex;align-items:end;gap:12px 16px;flex-wrap:wrap;padding:16px 18px;background:#f8fafc;border-bottom:1px solid var(--hire-line)}
.audit-filters label {display:grid;gap:5px;min-width:0;width:min(170px,100%);color:#405264;font-size:12px;font-weight:650}
.audit-filters label:has(.el-date-editor) {width:min(270px,100%)}
.audit-filters :deep(.el-date-editor) {width:100%}
.audit-filter-actions {display:flex;gap:7px}
.audit-filter-actions .el-button {margin:0}
.audit-count {display:flex;justify-content:space-between;gap:10px;padding:11px 18px;color:var(--hire-muted);font-size:12px}
.audit-count strong {color:var(--hire-ink);font-variant-numeric:tabular-nums}
.audit-surface>.hire-error {margin:10px 18px}
.audit-table-wrap {flex:1;min-height:0;overflow:auto}
.audit-table {width:100%;min-width:650px;border-collapse:collapse;text-align:start;font-size:13px}
.audit-table :is(th,td) {padding:11px 16px;text-align:start;border-bottom:1px solid var(--hire-line)}
.audit-table th {position:sticky;top:0;background:#eef3f6;color:#435768;font-size:12px;white-space:nowrap}
.audit-table tbody tr:hover {background:#f6fafb}
.audit-time {white-space:nowrap;color:#475b6d;font-variant-numeric:tabular-nums}
.audit-operation strong,.audit-actor {font-weight:650}
.audit-operation small {display:block;margin-top:3px;color:var(--hire-muted);font-size:12px;overflow-wrap:anywhere}
.audit-target span {display:block;max-width:250px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#475b6d}
.audit-result {display:inline-block;padding:2px 7px;border-radius:5px;background:#f7eee4;color:#805119;white-space:nowrap}
.audit-result[data-result="ok"] {background:#e7f4ed;color:#206142}
.audit-table .hire-empty {padding:32px 16px;text-align:center}
.audit-footer {display:flex;justify-content:flex-end;padding:10px 16px;border-top:1px solid var(--hire-line)}
@media (max-width:680px) {
  .audit-page .hire-heading {align-items:start;flex-wrap:wrap}
  .audit-filters {padding:12px}
  .audit-filters label {width:min(145px,100%)}
}
@media (max-height:500px) {
  .audit-page {height:auto;min-height:100%}
  .audit-table-wrap {max-height:56dvh}
}
</style>
