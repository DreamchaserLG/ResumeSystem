import type { Evidence } from './api/hr'

const sourceNote = /^(?:源库提取正文|源库记录\s+[A-Z]?\d+\s*·\s*.*内容重建)$/u
const sectionStart = /^(?:[•●▪·]|[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十\d]+[.、．)）]\s*|(?:工作内容|主要工作|主要职责|工作职责|工作业绩|项目职责|项目成果|个人总结|自我评价)(?:[:：]|$))/u
const sentenceEnd = /[。！？!?；;.]$/u
const unspaced = /[\p{Script=Han}，。！？、；：）】》]$/u
const nextUnspaced = /^[\p{Script=Han}，。！？、；：）】》]/u

function bySource(left: Evidence, right: Evidence) {
  return (left.reading_order ?? left.span_no) - (right.reading_order ?? right.span_no)
    || (left.start_offset ?? 0) - (right.start_offset ?? 0)
}

export function formatResumeText(entries: readonly Evidence[]) {
  const paragraphs: string[] = []
  const used = new Set<string>()
  let paragraph = ''
  for (const entry of [...entries].sort(bySource)) {
    const key = `${entry.span_no}:${entry.start_offset ?? 0}:${entry.text}`
    if (used.has(key)) continue
    used.add(key)
    for (const line of entry.text.split(/\r?\n/u)) {
      const value = line.trim().replace(/[\t\u00a0]+/gu, ' ')
        .replace(/(?<=[\p{Script=Han}，。！？、；：]) +(?=[\p{Script=Han}，。！？、；：])/gu, '')
      if (sourceNote.test(value)) continue
      if (paragraph && (!value || sectionStart.test(value) || sentenceEnd.test(paragraph))) {
        paragraphs.push(paragraph)
        paragraph = ''
      }
      if (!value) continue
      const space = paragraph && !(unspaced.test(paragraph) && nextUnspaced.test(value)) ? ' ' : ''
      paragraph += space + value
    }
  }
  if (paragraph) paragraphs.push(paragraph)
  return paragraphs.join('\n')
}

const experienceFields = {
  work: {name:'work.company', details:['work.title', 'work.period']},
  project: {name:'project.project_name', details:['project.role', 'project.period']},
} as const

export function resumeExperiences(entries: readonly Evidence[], kind: keyof typeof experienceFields) {
  const fields = experienceFields[kind]
  const groups = new Map<number, Evidence[]>()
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
    if (!name && !details.length && previous) previous.description.push(...description)
    else if (name || details.length || description.length) records.push({id,name,details,description})
  }
  return records.map(record => ({...record, description:formatResumeText(record.description)}))
}
