<script setup lang="ts">
import { computed } from 'vue'
import { BarChartOutline, PeopleOutline, PieChartOutline } from '@vicons/ionicons5'
import type { BoardProfiles, BoardSchoolTier } from '@/api/statistics'

const props = defineProps<{ profiles?: BoardProfiles }>()
const number = new Intl.NumberFormat('zh-CN')
const percent = new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:1})
const degreeLabels: Record<string,string> = {
  high_school:'高中及以下',associate:'大专',bachelor:'本科',master:'硕士',phd:'博士',other:'其他',unknown:'未识别',
}
const tierStyles: { code: BoardSchoolTier; label: string; color: string }[] = [
  {code:'is_985',label:'985 院校',color:'#187667'},
  {code:'is_211',label:'211 院校',color:'#536fb2'},
  {code:'is_double_first_class',label:'双一流院校',color:'#a96a37'},
  {code:'other',label:'其他院校',color:'#8866a5'},
  {code:'unknown',label:'院校未识别',color:'#718094'},
]
const covered = computed(()=>props.profiles?.covered ?? 0)
const genders = computed(()=>{
  const profile = props.profiles
  return [
    {code:'male',label:'男',color:'#536fb2',people:profile?.gender.male ?? 0},
    {code:'female',label:'女',color:'#a25183',people:profile?.gender.female ?? 0},
    {code:'other',label:'其他',color:'#77639b',people:profile?.gender.other ?? 0},
    {code:'unknown',label:'未记录',color:'#718094',people:covered.value-(profile?.gender_available ?? 0)},
  ].filter(item=>item.code==='male' || item.code==='female' || item.people>0)
})
const degrees = computed(()=>{
  const rows = props.profiles?.degree ?? []
  const byCode = new Map(rows.map(row=>[row.code,row.people]))
  const codes = [...new Set([...Object.keys(degreeLabels),...byCode.keys()])]
  const max = Math.max(1,...rows.map(row=>row.people))
  return codes.flatMap(code=>{
    const people = byCode.get(code)
    return people ? [{code,label:degreeLabels[code] ?? code,people,height:people*100/max+'%'}] : []
  })
})
const tiers = computed(()=>tierStyles.flatMap(item=>{
  const people = props.profiles?.tier[item.code]
  return people ? [{...item,people}] : []
}))
const pie = computed(()=>{
  if (tiers.value.length===1) return tiers.value[0]?.color ?? ''
  let start = 0
  const sectors = tiers.value.map(item=>{
    const end = start+item.people
    const slice = item.color+' '+start*100/covered.value+'% '+end*100/covered.value+'%'
    start = end
    return slice
  })
  return 'conic-gradient('+sectors.join(',')+')'
})
</script>

<template>
  <div class="profile-grid">
    <section class="profile-panel" aria-labelledby="profile-gender">
      <h3 id="profile-gender"><PeopleOutline aria-hidden="true"/>性别</h3>
      <p v-if="covered" class="profile-note">已记录 {{ number.format(profiles?.gender_available ?? 0) }} 人</p>
      <template v-if="covered">
        <div class="gender-strip" aria-hidden="true">
          <span v-for="item in genders" :key="item.code" :style="{flexGrow:item.people,'--series':item.color}"></span>
        </div>
        <ul class="gender-list">
          <li v-for="item in genders" :key="item.code">
            <span class="person" :data-shape="item.code" :style="{'--series':item.color}" aria-hidden="true"></span>
            <span>{{ item.label }}</span>
            <strong>{{ number.format(item.people) }} 人</strong>
            <small>{{ percent.format(item.people/covered) }}</small>
          </li>
        </ul>
      </template>
      <p v-else class="hire-empty">当前筛选暂无性别数据。</p>
    </section>

    <section class="profile-panel" aria-labelledby="profile-degree">
      <h3 id="profile-degree"><BarChartOutline aria-hidden="true"/>学历</h3>
      <p class="profile-note">每人按最高学历统计</p>
      <ul v-if="degrees.length" class="degree-chart">
        <li v-for="item in degrees" :key="item.code">
          <div class="degree-column">
            <div class="degree-prism" :style="{height:item.height}">
              <strong>{{ number.format(item.people) }}</strong>
            </div>
          </div>
          <span>{{ item.label }}</span>
        </li>
      </ul>
      <p v-else class="hire-empty">当前筛选暂无学历数据。</p>
    </section>

    <section class="profile-panel" aria-labelledby="profile-tier">
      <h3 id="profile-tier"><PieChartOutline aria-hidden="true"/>院校层级</h3>
      <p class="profile-note">每人按最高层级归类 · 985、211、双一流</p>
      <div v-if="tiers.length" class="tier-chart">
        <div class="tier-pie" :style="{'--pie-fill':pie}" aria-hidden="true">
          <i class="pie-side"></i><i class="pie-top"></i>
        </div>
        <ul class="tier-list">
          <li v-for="item in tiers" :key="item.code">
            <i :style="{backgroundColor:item.color}" aria-hidden="true"></i>
            <span>{{ item.label }}</span>
            <strong>{{ number.format(item.people) }} 人</strong>
            <small>{{ percent.format(item.people/covered) }}</small>
          </li>
        </ul>
      </div>
      <p v-else class="hire-empty">当前筛选暂无院校数据。</p>
    </section>
  </div>
</template>

<style scoped>
.profile-grid {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
.profile-panel {min-width:0;padding:14px 16px 18px;border:1px solid var(--board-line);border-radius:10px;background:white;
  box-shadow:0 3px 11px #29464b0d}
.profile-panel h3 {display:flex;align-items:center;gap:7px;color:#214750;font-size:14px}
.profile-panel h3 svg {width:16px;height:16px;color:var(--board-teal)}
.profile-note {margin:5px 0 12px;color:var(--board-muted);font-size:12px}
.gender-list,.degree-chart,.tier-list {list-style:none;padding:0;margin:0;font-size:12px;color:#405967}
.gender-list,.tier-list {display:grid;gap:6px}
.gender-list li,.tier-list li {display:grid;grid-template-columns:14px minmax(0,1fr) auto minmax(36px,auto);align-items:center;gap:6px}
.gender-list small,.tier-list small {text-align:end;color:#546e7b;font-variant-numeric:tabular-nums}
.gender-strip {display:flex;height:10px;margin:0 0 11px;overflow:hidden;border-radius:4px;box-shadow:0 3px 5px #263c6029}
.gender-strip span {min-width:0;flex-basis:0;background:linear-gradient(#fff6,transparent 34%,#18304132),var(--series)}
.person {display:block;position:relative;width:14px;height:23px;
  filter:drop-shadow(1.4px 1.5px 1px #20374a66);--person-surface:linear-gradient(105deg,color-mix(in srgb,var(--series) 45%,white),var(--series) 62%,color-mix(in srgb,var(--series) 70%,#142d45))}
.person::before,.person::after {content:'';position:absolute;background:var(--person-surface)}
.person::before {inset:1px 4px auto;height:6px;border-radius:50%}
.person::after {inset:8px 0 0;border-radius:4px;
  clip-path:polygon(21% 0,79% 0,100% 53%,82% 59%,71% 30%,72% 100%,54% 100%,50% 63%,46% 100%,28% 100%,29% 30%,18% 59%,0 53%)}
.person[data-shape=female]::after {
  clip-path:polygon(27% 0,73% 0,100% 52%,84% 59%,73% 31%,84% 75%,62% 75%,60% 100%,41% 100%,39% 75%,16% 75%,27% 31%,16% 59%,0 52%)}
.degree-chart {display:flex;justify-content:space-evenly;gap:4px;padding-top:19px;background:
  repeating-linear-gradient(to bottom,#e3eaed 0 1px,transparent 1px 25%) 0 18px/100% 110px no-repeat,
  linear-gradient(#dfe8eb,#dfe8eb) 0 128px/100% 1px no-repeat}
.degree-chart li {flex:1;min-width:0;text-align:center}
.degree-chart li > span {display:block;margin-top:7px;font-size:11px;overflow-wrap:anywhere}
.degree-column {height:110px;display:flex;justify-content:center;align-items:end}
.degree-prism {position:relative;width:min(46%,28px);min-height:2px;
  background:linear-gradient(100deg,#8294dd,#536fb2 64%,#476193);box-shadow:3px 3px 6px #182f483b}
.degree-prism::before,.degree-prism::after {content:'';position:absolute}
.degree-prism::before {inset:-4px -5px auto 0;height:4px;background:#a9b7ee;
  clip-path:polygon(0 100%,5px 0,100% 0,calc(100% - 5px) 100%)}
.degree-prism::after {inset:-4px -5px 0 100%;width:5px;background:#3e558c;
  clip-path:polygon(0 4px,100% 0,100% calc(100% - 4px),0 100%)}
.degree-prism strong {position:absolute;bottom:calc(100% + 5px);left:50%;transform:translateX(-50%);font-size:11px;white-space:nowrap}
.tier-chart {display:grid;grid-template-columns:minmax(72px,1fr) minmax(120px,1.35fr);gap:10px;align-items:center;min-height:145px}
.tier-pie {position:relative;width:100%;max-width:144px;aspect-ratio:1;justify-self:center}
.tier-pie i {position:absolute;inset:0;border-radius:50%;background:var(--pie-fill)}
.pie-top {transform:scaleY(.62);border:1px solid #ffffff7a;
  box-shadow:inset 0 12px 20px #fff5,inset 0 -8px 21px #19364626}
.pie-side {transform:translateY(9px) scaleY(.62);filter:brightness(.68);box-shadow:2px 7px 12px #223a4e50}
.tier-list i {width:9px;height:9px;border-radius:2px;box-shadow:inset 0 1px 1px #fff8}
.tier-list li {grid-template-columns:9px minmax(0,1fr) auto auto;gap:4px}
@media (max-width:1100px) {.tier-chart {grid-template-columns:1fr;gap:0}.tier-pie {max-width:111px;margin-block:-12px}}
@media (max-width:860px) {.profile-grid {grid-template-columns:1fr}.tier-chart {grid-template-columns:minmax(80px,1fr) minmax(120px,1.5fr);gap:12px}.tier-pie {margin-block:0}}
</style>

