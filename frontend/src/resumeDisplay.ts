import type { Evidence } from './api/hr'

const sourceNote = /^(?:源库提取正文|源库记录\s+[A-Z]?\d+\s*·\s*.*内容重建)$/u
const sectionStart = /^(?:[•●▪◦■◆·]|[-–—*]\s+|[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十]+[、)）]|\d+[.．](?!\d)|\d+[、)），,]|(?:工作内容|主要工作|主要职责|工作职责|工作业绩|项目职责|项目成果|项目描述|个人总结|自我评价)(?:[:：]|$))/iu
const subheading = /^(?:工作内容|主要职责|工作职责|岗位职责|工作业绩|项目简介|项目描述|项目职责|项目成果|技术栈)[:：]?$/u
const proseFields = new Set(['profile.summary','work.description','project.description','skill.description','source.unassigned'])
const unspaced = /[\p{Script=Han}，。！？、；：）】》]$/u
const nextUnspaced = /^[\p{Script=Han}，。！？、；：）】》]/u
const duration = String.raw`(?:\d+\s*年(?:\s*\d+\s*个月)?|\d+\s*个月|个月)`
const durationPrefix = new RegExp(String.raw`^[\[【(（]?\s*${duration}\s*[\]】)）]\s*`, 'u')
const durationOnly = new RegExp(String.raw`^[\[【(（]?\s*${duration}\s*[\]】)）]?$`, 'u')
const companyMetadata = /^[^|｜]{1,85}[|｜].{1,120}?工作描述\s*[:：]\s*/u
const comparable = (value:string) => value.normalize('NFKC').replace(/\s+/gu, '').toLowerCase()
const narrativeKey = (value:string) => comparable(value).replace(/[^\p{L}\p{N}]/gu,'')
const introductionHeading = /^(?:个人简介|个人总结|个人优势|自我评价)(?:\s*[:：]\s*|$)/u

function cleanWorkLine(line:string) {
  const value = line.replace(durationPrefix, '')
  const template = companyMetadata.exec(value)?.[0]
  if (template && /\d[\d\s–—~～+\-]*人/u.test(template)) return value.slice(template.length)
  return value.replace(/^工作描述\s*[:：]\s*/u, '')
}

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

export function formatResumeText(entries: readonly Evidence[], headers:readonly string[] = [], work=false) {
  const paragraphs: string[] = []
  const used = new Set<string>()
  const headings = new Set(headers.map(comparable))
  const seenLines = new Set<string>()
  let previousLine = ''
  let paragraph = ''
  for (const entry of [...entries].sort(bySource)) {
    const key = `${entry.span_no}:${entry.start_offset ?? 0}:${entry.text}`
    if (used.has(key)) continue
    used.add(key)
    for (const line of withParagraphs(entry).split(/\r?\n/u)) {
      const normalized = line.trim().replace(/█+/gu, '…').replace(/[\t\u00a0]+/gu, ' ')
        .replace(/(?<=[\p{Script=Han}，。！？、；：]) +(?=[\p{Script=Han}，。！？、；：])/gu, '')
      const value = work ? cleanWorkLine(normalized) : normalized
      const identity = comparable(value)
      if (sourceNote.test(value) || work && durationOnly.test(value)
          || identity && (headings.has(identity) || identity===previousLine || seenLines.has(identity))) continue
      if (identity.length>=6) seenLines.add(identity)
      if (identity) previousLine=identity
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
  const seenParagraphs = new Set<string>()
  const text = paragraphs.filter(value=>{
    const key = comparable(value)
    if (seenParagraphs.has(key)) return false
    seenParagraphs.add(key)
    return true
  }).join('\n')
  const middle = Math.floor(text.length/2)
  const first = text.slice(0,middle).trim()
  const second = text.slice(middle).trim()
  return first.length >= 6 && comparable(first) === comparable(second) ? first : text
}

const experienceFields = {
  work: {name:'work.company', details:['work.title', 'work.period']},
  project: {name:'project.project_name', details:['project.role', 'project.period']},
} as const

function scalarEvidence(entries: readonly Evidence[]) {
  const corrected = entries.filter(entry=>entry.extraction_method==='manual')
  const authority = entries.filter(entry=>entry.extraction_method==='moka')
  const selected = corrected.length ? corrected : authority.length ? authority : entries
  const seen = new Set<string>()
  return [...selected].sort(bySource).flatMap(entry=>{
    const text=entry.text.split(/\r?\n/u).map(line=>line.trim()).filter(line=>{
      const value = comparable(line)
      if (!value || seen.has(value) || entry.field_key==='work.title' && durationOnly.test(line)) return false
      seen.add(value)
      return true
    }).join('\n')
    return text ? [{...entry,text}] : []
  })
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
    const name = formatResumeText(scalarEvidence(group.filter(entry => entry.field_key === fields.name)))
    const details = [...new Map(fields.details
      .flatMap(key=>scalarEvidence(group.filter(entry=>entry.field_key===key)))
      .map(entry=>[comparable(entry.text).toLowerCase(),entry.text.trim()] as const)
      .filter(([value])=>value!==comparable(name).toLowerCase())).values()]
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
  const displayed = records.map(record => ({
    ...record, description:formatResumeText(record.description,[record.name,...record.details],kind==='work'),
  }))
  const datedCompanies=new Set(displayed.filter(row=>row.details.length || row.description).map(row=>comparable(row.name)))
  return displayed.filter(record => {
    if (!record.name && !record.details.length && !record.description) return false
    if (kind==='work' && !record.details.length && !record.description) {
      const companies=record.name.split(/[&＆]/u).map(comparable)
      if (companies.length>1 && companies.every(company=>datedCompanies.has(company))) return false
    }
    const key=JSON.stringify([comparable(record.name),record.details.map(comparable).sort(),comparable(record.description)])
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

function trimRepeatedNarrative(value:string) {
  const key=narrativeKey(value)
  const middle=key.length/2
  if (middle<12 || middle%1 || key.slice(0,middle)!==key.slice(middle)) return value
  let consumed=0, offset=0
  for (const char of value) {
    const length=narrativeKey(char).length
    if (length && consumed>=middle) break
    consumed+=length
    offset+=char.length
  }
  const first=value.slice(0,offset).trim()
  const ending=value.match(/[。！？.!?]$/u)?.[0]
  return ending ? first.replace(/[,，;；、]$/u,ending) : first
}

function distinctNarrative(text:string, seen:Set<string>) {
  const paragraphs:string[]=[]
  for (const paragraph of text.split('\n')) {
    const value=trimRepeatedNarrative(paragraph.trim().replace(introductionHeading,''))
    const sentences=value.split(/(?<=[。！？!?；;])/u).filter(sentence=>{
      const key=narrativeKey(sentence)
      if (key.length<6) return true
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
    const result=sentences.join('').trim()
    if (result) paragraphs.push(result)
  }
  return paragraphs.join('\n')
}

export function resumeNarratives(evidence:readonly Evidence[]) {
  const written=new Set<string>()
  const summary=distinctNarrative(formatResumeText(evidence.filter(row=>row.field_key==='profile.summary')),written)
  const supplemental=formatResumeText(evidence.filter(row=>row.field_key==='source.unassigned'))
  const extraText=distinctNarrative(supplemental,written)
  return {summary,extraText}
}

export function resumeFieldGroups(evidence:readonly Evidence[], extraText?:string) {
  const groups=new Map<string,Evidence[]>()
  const fields=new Map<string,Evidence[]>()
  const displayedValues=new Set<string>()
  for(const entry of evidence) {
    const category=entry.field_key.split('.')[0]
    if(category==='work' || category==='project' || entry.field_key==='profile.summary'
        || extraText!==undefined && entry.field_key==='source.unassigned') continue
    const key=entry.record_no+':'+entry.field_key
    const parts=fields.get(key) ?? []
    parts.push(entry)
    fields.set(key,parts)
  }
  for(const parts of fields.values()) {
    parts.sort(bySource)
    const isProse=proseFields.has(parts[0].field_key)
    const displayed=isProse ? parts : scalarEvidence(parts)
    if(!displayed.length) continue
    const first=displayed[0]
    const category=first.field_key.split('.')[0]
    const candidates=isProse ? [formatResumeText(displayed)] : displayed.map(part=>part.text)
    const text=candidates.filter(value=>{
      const key=first.field_key+':'+comparable(value)
      if (!value || displayedValues.has(key)) return false
      displayedValues.add(key)
      return true
    }).join(' / ')
    if(!text) continue
    const group=groups.get(category) ?? []
    group.push({...first,text})
    groups.set(category,group)
  }
  const supplemental=evidence.find(row=>row.field_key==='source.unassigned')
  if (extraText && supplemental) groups.set('source',[{...supplemental,text:extraText,locator:{}}])
  return [...groups.entries()]
}
