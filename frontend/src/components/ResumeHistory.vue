<script setup lang="ts">
import type { resumeExperiences } from '@/resumeDisplay'

defineProps<{ sections: {title:string; records:ReturnType<typeof resumeExperiences>}[] }>()
</script>

<template>
  <div v-if="sections.length" class="resume-history">
    <section v-for="section in sections" :key="section.title" :aria-label="section.title">
      <h5>{{ section.title }}</h5>
      <article v-for="record in section.records" :key="record.id">
        <h6 v-if="record.name">{{ record.name }}</h6>
        <p v-if="record.details.length" class="resume-history-meta">{{ record.details.join(' · ') }}</p>
        <p v-if="record.description" class="resume-history-body">{{ record.description }}</p>
      </article>
    </section>
  </div>
</template>

<style scoped>
.resume-history {display:grid;gap:12px;min-width:0;margin-top:8px}
.resume-history section {display:grid;gap:5px}
.resume-history h5 {font-size:13px;color:var(--hire-accent-dark)}
.resume-history article {min-width:0;border-inline-start:2px solid #b9d8d2;padding:3px 0 5px 9px}
.resume-history h6 {font-size:13px;line-height:1.5;white-space:pre-wrap;overflow-wrap:anywhere}
.resume-history p {margin:3px 0 0;line-height:1.65;white-space:pre-wrap;overflow-wrap:anywhere}
.resume-history-meta {font-size:12px;color:var(--hire-muted)}
.resume-history-body {font-size:13px}
</style>
