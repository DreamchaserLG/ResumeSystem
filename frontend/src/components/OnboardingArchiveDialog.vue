<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElButton, ElDialog, ElOption, ElSelect } from 'element-plus'
import { ensureArchiveFolder } from '@/api/ftpCatalog'
import ResumeBatchImport from '@/components/ResumeBatchImport.vue'

const props = defineProps<{modelValue:boolean; year?:number}>()
const emit = defineEmits<{ 'update:modelValue':[open:boolean]; archived:[path:string] }>()
const firstYear = 2000
const currentYear = computed(() => Number(new Intl.DateTimeFormat('zh-CN', {
  timeZone:'Asia/Shanghai', year:'numeric',
}).formatToParts(new Date()).find(part=>part.type==='year')?.value))
const years = computed(() => Array.from({length:currentYear.value-firstYear+1}, (_,index)=>currentYear.value-index))
const year = ref<number>()
const month = ref<number>()
const savedPath = ref('')
const error = ref('')
const pending = ref(false)
const upload = ref<{path:string; mode:'single'|'batch'}>()
const uploadOpen = ref(false)

watch(() => props.modelValue, open => {
  if (open) {
    year.value = props.year
    month.value = undefined
  }
}, {immediate:true})
watch([year, month], () => {
  savedPath.value = ''
  error.value = ''
})

async function prepareFolder(mode?:'single'|'batch') {
  if (!year.value || !month.value || pending.value) return
  pending.value = true
  error.value = ''
  try {
    const {path} = await ensureArchiveFolder(year.value, month.value)
    savedPath.value = path
    if (mode) {
      upload.value = {path,mode}
      emit('update:modelValue',false)
      uploadOpen.value = true
    }
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <ElDialog :model-value="modelValue" title="入职人员" width="min(520px, 95vw)" append-to-body align-center
    :close-on-click-modal="!pending" :close-on-press-escape="!pending" :show-close="!pending"
    @update:model-value="emit('update:modelValue',$event)">
    <div class="archive-fields">
      <label>年份
        <ElSelect v-model="year" placeholder="选择年份" aria-label="年份" :disabled="pending || props.year!==undefined">
          <ElOption v-for="value in years" :key="value" :label="value+'年'" :value="value"/>
        </ElSelect>
      </label>
      <label>月份
        <ElSelect v-model="month" placeholder="选择月份" aria-label="月份" :disabled="pending || !year">
          <ElOption v-for="value in 12" :key="value" :label="value+'月'" :value="value"/>
        </ElSelect>
      </label>
    </div>
    <p v-if="error" class="hire-error" role="alert">{{ error }}</p>
    <p v-if="savedPath" class="hire-muted" role="status">
      {{ savedPath }}
      <RouterLink class="hire-inline-button" :to="{name:'jobs', query:{archive:savedPath}}"
        @click="emit('update:modelValue',false)">查看文件夹</RouterLink>
    </p>
    <template #footer>
      <ElButton :loading="pending" :disabled="!year || !month" @click="prepareFolder()">新建文件夹</ElButton>
      <ElButton :disabled="!year || !month || pending" @click="prepareFolder('single')">导入简历</ElButton>
      <ElButton type="primary" :disabled="!year || !month || pending" @click="prepareFolder('batch')">批量导入</ElButton>
    </template>
  </ElDialog>
  <ResumeBatchImport v-if="upload" :key="upload.path+':'+upload.mode" v-model="uploadOpen"
    :jobs="[]" :mode="upload.mode" :archive-path="upload.path" @archived="emit('archived',$event)"/>
</template>

<style scoped>
.archive-fields {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.archive-fields label {display:grid;gap:6px}
</style>
