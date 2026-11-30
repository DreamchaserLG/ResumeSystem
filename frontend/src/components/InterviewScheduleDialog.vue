<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElButton, ElConfigProvider, ElDatePicker, ElDialog, ElInput } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { dateLabel } from '@/api/hr'
import type { InterviewSchedule } from '@/api/talent'

const props = defineProps<{modelValue:boolean;saving:boolean;error:string;previous?:string}>()
const emit = defineEmits<{ 'update:modelValue':[boolean]; submit:[InterviewSchedule] }>()
const open = computed({get:()=>props.modelValue,set:value=>emit('update:modelValue',value)})
const time = ref<Date|null>(null)
const note = ref('')
const validation = ref('')
const previousTime = computed(()=>Date.parse(props.previous || '') || 0)
watch(()=>props.modelValue, value=>{
  if (value) {
    time.value=null
    note.value=''
    validation.value=''
  }
})
function submit() {
  if (!time.value || props.saving) return
  if (time.value.getTime()<=Math.max(Date.now(),previousTime.value)) {
    validation.value=previousTime.value>Date.now() ? '新一场面试时间必须晚于已安排的最后一场' : '面试时间需要晚于当前时间'
    return
  }
  validation.value=''
  emit('submit',{scheduled_at:time.value.toISOString(),note:note.value.trim() || null})
}
</script>

<template>
  <ElDialog v-model="open" title="安排面试" width="min(440px, 92vw)" append-to-body :close-on-click-modal="!saving"
    :close-on-press-escape="!saving" :show-close="!saving">
    <div class="interview-form">
      <p v-if="validation || error" class="hire-error" role="alert">{{ validation || error }}</p>
      <p v-if="previous" class="hire-muted">上一场面试于 {{ dateLabel(previous) }}。请安排更晚的时间。</p>
      <ElConfigProvider :locale="zhCn">
        <ElDatePicker v-model="time" type="datetime" placeholder="选择面试时间" aria-label="面试时间" style="width:100%"
          :disabled-date="(day:Date)=>day.getTime()+86400000<=Math.max(Date.now(),previousTime)" @change="validation=''"/>
      </ElConfigProvider>
      <ElInput v-model="note" type="textarea" :rows="3" maxlength="1000" aria-label="面试备注" placeholder="面试备注（可选）"/>
    </div>
    <template #footer>
      <ElButton :disabled="saving" @click="open=false">取消</ElButton>
      <ElButton type="primary" :loading="saving" :disabled="!time" @click="submit">保存</ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.interview-form {display:grid;gap:8px}
</style>
