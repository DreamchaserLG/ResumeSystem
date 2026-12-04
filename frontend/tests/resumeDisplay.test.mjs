import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/resumeDisplay.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {compilerOptions:{target:ts.ScriptTarget.ES2022, module:ts.ModuleKind.ESNext}})
const { formatResumeText, resumeExperiences } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))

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
