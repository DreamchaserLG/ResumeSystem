import type { Evidence } from './api/hr'

const sourceNote = /^(?:源库提取正文|源库记录\s+[A-Z]?\d+\s*·\s*.*内容重建)$/u
const sectionStart = /^(?:[•●▪◦■◆·]|[-–—*]\s+|[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十]+[、)）]|\d+[.．](?!\d)|\d+[、)），,]|(?:工作内容|主要工作|主要职责|工作职责|工作业绩|项目职责|项目成果|项目描述|个人总结|自我评价)(?:[:：]|$))/iu
const subheading = /^(?:工作内容|主要职责|工作职责|岗位职责|工作业绩|项目简介|项目描述|项目职责|项目成果|技术栈)[:：]?$/u
const proseFields = new Set(['profile.summary','work.description','project.description','skill.description','source.unassigned'])
const unspaced = /[\p{Script=Han}，。！？、；：）】》]$/u
const nextUnspaced = /^[\p{Script=Han}，。！？、；：）】》]/u

function bySource(left: Evidence, right: Evidence) {
  return (left.reading_order ?? left.span_no) - (right.reading_order ?? right.span_no)
    || left.span_no - right.span_no || (left.start_offset ?? 0) - (right.start_offset ?? 0)
}

function withParagraphs(entry:Evidence) {
  const locator=entry.locator
  const start=entry.start_offset ?? 0
  const chars=[...entry.text]
  const offsets=new Set((locator?.paragraph_starts ?? []).map(offset=>offset-start))
  if(start===0 && (locator?.docx_para!=null || entry.extraction_method==='manual')) offsets.add(0)
  return chars.map((char,index)=>(offsets.has(index) ? '\n' : '')+char).join('')
}

export function formatResumeText(entries: readonly Evidence[]) {
  const paragraphs: string[] = []
  const used = new Set<string>()
  let paragraph = ''
  for (const entry of [...entries].sort(bySource)) {
    const key = `${entry.span_no}:${entry.start_offset ?? 0}:${entry.text}`
    if (used.has(key)) continue
    used.add(key)
    for (const line of withParagraphs(entry).split(/\r?\n/u)) {
      const value = line.trim().replace(/█+/gu, '…').replace(/[\t\u00a0]+/gu, ' ')
        .replace(/(?<=[\p{Script=Han}，。！？、；：]) +(?=[\p{Script=Han}，。！？、；：])/gu, '')
      if (sourceNote.test(value)) continue
      if (paragraph && (!value || sectionStart.test(value) || subheading.test(paragraph))) {
        paragraphs.push(paragraph)
        paragraph = ''
      }
      if (!value) continue
      if (paragraph.endsWith('\u00ad')) paragraph = paragraph.slice(0,-1) + value
      else {
        const space = paragraph && !(unspaced.test(paragraph) && nextUnspaced.test(value)) ? ' ' : ''
        paragraph += space + value
      }
    }
  }
  if (paragraph) paragraphs.push(paragraph)
  return paragraphs.join('\n')
}

const experienceFields = {
  work: {name:'work.company', details:['work.title', 'work.period']},
  project: {name:'project.project_name', details:['project.role', 'project.period']},
} as const

const comparable = (value:string) => value.normalize('NFKC').replace(/\s+/gu, '')

function workDescription(entries:readonly Evidence[]) {
  const seen = new Set<string>()
  const unique = [...entries].sort(bySource).filter(entry => {
    const key = comparable(entry.text)
    if (key.length < 6) return true
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
  const text = formatResumeText(unique)
  const middle = Math.floor(text.length/2)
  const first = text.slice(0,middle).trim()
  const second = text.slice(middle).trim()
  return first.length >= 6 && comparable(first) === comparable(second) ? first : text
}

export function resumeExperiences(entries: readonly Evidence[], kind: keyof typeof experienceFields) {
  const fields = experienceFields[kind]
  const groups = new Map<number, Evidence[]>()
  const sectionBoundaries = entries.filter(entry => /^(?:project|education)\./u.test(entry.field_key))
  const descriptionKey = `${kind}.description`
  for (const entry of [...entries].sort((a,b) => a.record_no - b.record_no || bySource(a,b))) {
    if (!entry.field_key.startsWith(`${kind}.`)) continue
    const group = groups.get(entry.record_no) ?? []
    group.push(entry)
    groups.set(entry.record_no, group)
  }
  const records: {id:number; name:string; details:string[]; description:Evidence[]}[] = []
  for (const [id, group] of groups) {
    const name = formatResumeText(group.filter(entry => entry.field_key === fields.name))
    const details = [...new Set(group.filter(entry => fields.details.some(key => key === entry.field_key))
      .map(entry => entry.text.trim()).filter(Boolean))]
    const description = group.filter(entry => entry.field_key === descriptionKey)
    const previous = records.at(-1)
    const last = previous?.description.at(-1)
    if (kind==='work' && !name && !details.length && description.length && previous
        && (previous.name || previous.details.length)
        && (!last || bySource(description[0], last) >= 0)
        && !sectionBoundaries.some(entry => entry.record_no > previous.id && entry.record_no < id)) {
      previous.description.push(...description)
    } else if (name || details.length || description.length) records.push({id,name,details,description})
  }
  const seen = new Set<string>()
  return records.map(record => ({
    ...record, description:kind==='work' ? workDescription(record.description) : formatResumeText(record.description),
  })).filter(record => {
    if (!record.name && !record.details.length && !record.description) return false
    if (kind!=='work') return true
    const key=JSON.stringify([comparable(record.name),record.details.map(comparable).sort(),comparable(record.description)])
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

export function resumeFieldGroups(evidence:readonly Evidence[]) {
  const groups=new Map<string,Evidence[]>()
  const fields=new Map<string,Evidence[]>()
  for(const entry of evidence) {
    const category=entry.field_key.split('.')[0]
    if(category==='work' || category==='project' || entry.field_key==='profile.summary') continue
    const key=entry.record_no+':'+entry.field_key
    const parts=fields.get(key) ?? []
    parts.push(entry)
    fields.set(key,parts)
  }
  for(const parts of fields.values()) {
    parts.sort(bySource)
    const first=parts[0]
    const category=first.field_key.split('.')[0]
    const text=proseFields.has(first.field_key) ? formatResumeText(parts)
      : [...new Set(parts.map(part=>part.text.trim()).filter(Boolean))].join(' / ')
    if(!text) continue
    const group=groups.get(category) ?? []
    group.push({...first,text})
    groups.set(category,group)
  }
  return [...groups.entries()]
}
