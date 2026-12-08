import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/resumeDisplay.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {compilerOptions:{target:ts.ScriptTarget.ES2022, module:ts.ModuleKind.ESNext}})
const { formatResumeText, resumeExperiences, resumeFieldGroups, resumeNarratives } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))

const part = (number, text, record = 1, field = 'profile.summary') =>
  ({ span_no:number, reading_order:number, record_no:record, text, field_key:field })

test('简介按阅读顺序连接软换行并保留正文首尾', () => {
  const first = part(1, '负责企业数字化系')
  assert.equal(formatResumeText([
    part(4, '• 使用 Java\nSpring 完成第二阶段。'), part(3, '源库提取正文'), part(2, '统改造。'), first, first,
  ]), '负责企业数字化系统改造。\n• 使用 Java Spring 完成第二阶段。')
})

test('完整经历保留日期之间的记录边界和最后一个续段', () => {
  const records=resumeExperiences([
    part(1, '第一家公司', 1, 'work.company'),
    part(2, '负责基础架构和', 1, 'work.description'),
    part(3, '平台交付。', 2, 'work.description'),
    part(4, '2023 至今', 3, 'work.period'),
    part(5, '第二段独立经历。', 3, 'work.description'),
  ], 'work')
  assert.equal(records.length, 2)
  assert.equal(records[0].description, '负责基础架构和平台交付。')
  assert.deepEqual(records[1].details, ['2023 至今'])
  assert.equal(records[1].description, '第二段独立经历。')
})

test('保持项目中的真正分段，跨页续句仍连贯', () => {
  const rows=[
    {...part(1,'进行了核心平',1,'project.description'),locator:{page:1}},
    {...part(2,'台交付；并支持全量迁移。',1,'project.description'),locator:{page:2}},
    {...part(3,'保留了另一个段落。',1,'project.description'),locator:{page:2,paragraph_starts:[0]}},
  ]
  assert.equal(resumeExperiences(rows,'project')[0].description,'进行了核心平台交付；并支持全量迁移。\n保留了另一个段落。')
})

test('工作经历去除重复正文，保留真实分段和同一公司不同任职时间', () => {
  const evidence=[
    part(1, '示例任职公司', 1, 'work.company'),
    part(2, '2022.01–2023.12', 1, 'work.period'),
    part(3, '负责维护库存报表。', 1, 'work.description'),
    part(4, '负责维护库存报表。', 1, 'work.description'),
    {...part(5, '每月核验系统记录。', 1, 'work.description'),locator:{page:2,paragraph_starts:[0]}},
    part(6, '示例任职公司', 2, 'work.company'),
    part(7, '2022.01–2023.12', 2, 'work.period'),
    {...part(8, '负责维护库存报表。\n\n每月核验系统记录。', 2, 'work.description'),locator:{page:2}},
    part(9, '示例任职公司', 3, 'work.company'),
    part(10, '2024.01–2025.12', 3, 'work.period'),
    part(11, '负责维护库存报表。负责维护库存报表。', 3, 'work.description'),
  ]
  const records=resumeExperiences(evidence,'work')
  assert.equal(records.length,2)
  assert.equal(records[0].description,'负责维护库存报表。\n每月核验系统记录。')
  assert.equal(records[1].description,'负责维护库存报表。')
})

test('不同原文坐标中的同一公司和岗位各显示一次', () => {
  const entries=[
    part(1,'示例公司',1,'work.company'),
    part(2,'示例 公司',1,'work.company'),
    part(3,'财务专员',1,'work.title'),
    part(4,'财务 专员',1,'work.title'),
    part(5,'示例公司',1,'work.title'),
    part(6,'2025.01 至今',1,'work.period'),
  ]
  assert.deepEqual(resumeExperiences(entries,'work')[0], {
    id:1,name:'示例公司',details:['财务专员','2025.01 至今'],description:'',
  })
})

test('结构化来源替代同字段重复坐标，独立项目保留各自名称', () => {
  const evidence=[
    part(1,'示例旧名',1,'project.project_name'),
    {...part(0,'示例项目',1,'project.project_name'),extraction_method:'moka'},
    part(2,'另一项目',2,'project.project_name'),
  ]
  assert.deepEqual(resumeExperiences(evidence,'project').map(row=>row.name),['示例项目','另一项目'])
})

test('任职标题和时长残片过滤后保留正文及不同任期', () => {
  const evidence = [
    part(1, '示例公司甲', 1, 'work.company'),
    part(2, '会计', 1, 'work.title'),
    part(3, '2021.01–2023.12', 1, 'work.period'),
    part(4, '会计\n会计', 1, 'work.description'),
    part(5, '个月]食品/饮料 | 50-150人 | 外资工作描述：负责区域经销', 1, 'work.description'),
    part(6, '商应收。', 1, 'work.description'),
    part(7, '示例公司甲&示例公司乙\n示例公司甲&示例公司乙', 2, 'work.company'),
    part(8, '示例公司乙', 3, 'work.company'),
    part(9, '[7年5个月', 3, 'work.title'),
    part(10, '2024.01至今', 3, 'work.period'),
    part(11, '财务专员\n财务专员', 3, 'work.description'),
    part(12, '个月]', 3, 'work.description'),
    part(13, '示例公司乙', 4, 'work.company'),
    part(14, '2015.01–2020.01', 4, 'work.period'),
  ]
  assert.deepEqual(resumeExperiences(evidence,'work'), [
    {id:1,name:'示例公司甲',details:['会计','2021.01–2023.12'],description:'负责区域经销商应收。'},
    {id:3,name:'示例公司乙',details:['2024.01至今'],description:'财务专员'},
    {id:4,name:'示例公司乙',details:['2015.01–2020.01'],description:''},
  ])
})

test('全字段视图重复标量只展示一次，保留别的值', () => {
  const rows = [
    part(1, '示例大学\n示例大学', 1, 'education.school_raw'),
    part(2, '示例 大学', 2, 'education.school_raw'),
    part(3, '另一所大学', 3, 'education.school_raw'),
  ]
  assert.deepEqual(resumeFieldGroups(rows)[0][1].map(row=>row.text), ['示例大学','另一所大学'])
})

test('简介与补充原文重复的句段只显示一次，保留独立内容', () => {
  const rows = [
    part(1,'个人简介：负责区域财务报表与核算。熟悉月度结算；负责区域财务报表与核算！'),
    part(2,'负责区域财务报表与核算。持有会计专业资格证书。',2,'source.unassigned'),
  ]
  const view=resumeNarratives(rows)
  assert.deepEqual(view,{summary:'负责区域财务报表与核算。熟悉月度结算；',extraText:'持有会计专业资格证书。'})
  assert.equal(resumeFieldGroups(rows,view.extraText)[0][1][0].text,view.extraText)
})

test('同段简介的两份副本换行不同仍只展示一次', () => {
  const rows=[part(1,'负责核算与分析及编制预算，负责核算与分析及编制预算。')]
  assert.equal(resumeNarratives(rows).summary,'负责核算与分析及编制预算。')
})
