<script setup lang="ts">
import { computed } from 'vue'
import type { JobMatchScore } from '@/api/hr'

const props = defineProps<{
  score?: JobMatchScore | null
  percent?: number | null
  matchedSkills?: string[]
}>()

const total = computed(() => props.score?.total ?? props.percent)
const contentLimited = computed(() => {
  const score = props.score
  return score?.content_cap != null && score.content_cap < (score.total_before_content_cap ?? score.total)
})
const matched = computed(() => [...new Set(props.matchedSkills)])
const missing = computed(() => [...new Set(props.score?.missing_required_skills)])
const dimensions = computed(() => {
  const score = props.score
  if (!score) return []
  const educationStatus = {
    meets_requirement: '符合',
    below_requirement: '未达要求',
    unverified: '简历未体现',
    not_required: '不限',
  }[score.education_status]
  const experienceStatus = score.experience_status === 'not_required' ? '不限'
    : score.experience_months == null ? '简历未体现'
    : score.experience_months >= (score.required_experience_months ?? 0) ? '符合' : '未达要求'

  return [
    { label: '技能', points: score.skill, status: score.skill == null ? '岗位未设置' : missing.value.length ? '有必备技能缺失' : '' },
    { label: '职责与要求', points: score.semantic, status: score.semantic === 0 ? '暂无匹配' : '' },
    { label: '年限', points: score.experience, status: experienceStatus },
    { label: '学历', points: score.education_status === 'not_required' ? null : score.education, status: educationStatus },
  ]
})
</script>

<template>
  <section class="match-card" aria-label="岗位匹配度">
    <header class="match-heading">
      <h3>岗位匹配度</h3>
      <strong v-if="total != null">{{ total.toFixed(2) }}<span>%</span></strong>
    </header>
    <p v-if="contentLimited && score" class="match-content-limit">
      有效工作与项目描述共 {{ score.content_experience_chars }} 字符，匹配度上限 {{ score.content_cap }}%
    </p>
    <div v-if="matched.length || score?.skill_coverage === 0" class="match-skills">
      <h4>符合的核心技能</h4>
      <ul v-if="matched.length" class="skill-list">
        <li v-for="skill in matched" :key="skill">{{ skill }}</li>
      </ul>
      <p v-else>暂无符合项</p>
    </div>
    <div v-if="missing.length" class="match-skills">
      <h4>缺失的必备技能</h4>
      <ul class="skill-list missing-skills">
        <li v-for="skill in missing" :key="skill">{{ skill }}</li>
      </ul>
    </div>
    <dl v-if="dimensions.length" class="match-dimensions" aria-label="维度评分">
      <div v-for="dimension in dimensions" :key="dimension.label">
        <dt>{{ dimension.label }}</dt>
        <dd>
          <strong v-if="dimension.points != null">{{ dimension.points.toFixed(2) }}<small> 分</small></strong>
          <span v-if="dimension.status">{{ dimension.status }}</span>
        </dd>
      </div>
    </dl>
    <slot v-else />
  </section>
</template>

<style scoped>
.match-card {margin-bottom:12px;padding:12px;border:1px solid #dbece8;border-radius:8px;background:linear-gradient(135deg,#f1faf7,#f8fbff)}
.match-heading {display:flex;align-items:center;justify-content:space-between;gap:8px}
.match-heading h3 {font-size:14px}
.match-heading strong {color:#176c60;font-size:24px;line-height:1.2;font-variant-numeric:tabular-nums}
.match-heading strong span {font-size:14px}
.match-skills {margin-top:10px}
.match-content-limit {margin:8px 0 0;color:#805919;font-size:12px;line-height:1.5}
.match-skills :is(h4,p) {font-size:12px;line-height:1.5}
.match-skills p {color:#4d6b72}
.skill-list {display:flex;flex-wrap:wrap;gap:5px;margin:5px 0 0;padding:0;list-style:none}
.skill-list li {padding:2px 7px;border:1px solid #c9e7d8;border-radius:5px;background:#e5f4eb;color:#216547;font-size:12px;line-height:1.45;overflow-wrap:anywhere}
.missing-skills li {border-color:#ebdec4;background:#f9f0e0;color:#805919}
.match-dimensions {display:grid;grid-template-columns:repeat(auto-fit,minmax(100px,1fr));gap:6px;margin:10px 0 0}
.match-dimensions>div {padding:7px;border:1px solid #dceae7;border-radius:6px;background:#fff}
.match-dimensions dt,.match-dimensions dd span,.match-dimensions small {color:#4d6b72;font-size:11px}
.match-dimensions dd {display:grid;gap:2px;margin:2px 0 0;line-height:1.3}
.match-dimensions strong {color:var(--hire-ink);font-size:15px;font-variant-numeric:tabular-nums}
</style>
