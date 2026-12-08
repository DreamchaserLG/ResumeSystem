<script setup lang="ts">
import { ref, watch } from 'vue'
import { PersonOutline } from '@vicons/ionicons5'

const props = defineProps<{src?:string | null; gender?:string | null}>()
const failed = ref(false)
watch(() => props.src, () => { failed.value = false })
</script>

<template>
  <span class="candidate-portrait" aria-hidden="true">
    <img v-if="src && !failed" :src="src" alt="" @error="failed=true">
    <svg v-else-if="gender==='male'" class="portrait-icon portrait-male" viewBox="0 0 24 24">
      <path d="M3 22v-1.1c0-3.2 2.8-5.1 6.1-5.8a4.6 4.6 0 0 0 5.8 0c3.3.7 6.1 2.6 6.1 5.8V22Z" fill="currentColor"/>
      <path d="M7.5 7.7v2.4a4.5 4.5 0 0 0 9 0V7.7Z" fill="var(--portrait-face)"/>
      <path d="M6.8 8.9V6.6a4.9 4.9 0 0 1 5-5h.6c3 0 4.8 1.7 4.8 4.7v2.6c-1.4-.2-2.6-1.1-3.2-2.3-1.6 1.5-4.2 2.3-7.2 2.3Z" fill="currentColor"/>
    </svg>
    <svg v-else-if="gender==='female'" class="portrait-icon portrait-female" viewBox="0 0 24 24">
      <path d="M5.5 9.3C5.5 4.5 8 1.6 12 1.6s6.5 2.9 6.5 7.7v2.5c0 1.8.5 2.8 1.1 3.7H4.4c.6-.9 1.1-1.9 1.1-3.7Z" fill="currentColor"/>
      <path d="M3 22v-1.1c0-3.2 2.8-5.1 6.1-5.8a4.6 4.6 0 0 0 5.8 0c3.3.7 6.1 2.6 6.1 5.8V22Z" fill="currentColor"/>
      <path d="M7.5 8.7c2.3-.1 4.4-1.1 5.8-2.7.7 1.2 1.8 2 3.2 2.4v1.7a4.5 4.5 0 0 1-9 0Z" fill="var(--portrait-face)"/>
    </svg>
    <slot v-else><PersonOutline class="portrait-icon"/></slot>
  </span>
</template>

<style scoped>
.candidate-portrait {display:grid;place-items:center;overflow:hidden}
.candidate-portrait img {display:block;width:100%;height:100%;object-fit:cover}
.portrait-icon {display:block;width:64%;height:64%}
.portrait-male {color:#286387;--portrait-face:#a7cddd}
.portrait-female {color:#79548b;--portrait-face:#d4bce1}
</style>
