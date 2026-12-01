import assert from 'node:assert/strict'
import test from 'node:test'
import { alignBilingualParagraphs, reflow } from '../packages/shared/src/reflow.ts'

test('roman sub-items (i)/(ii) never collide with numeric subsections (1)/(2) on lettered sections like 48J', () => {
  const orig = [
    '48J.—(1) Subject to subsection (2), the Commission may, if it is satisfied that —',
    '(a) an organisation has contravened Part 3; or',
    '(b) a person has contravened —',
    '(i) any provision of Part 9; or',
    '(ii) section 48B(1),',
    'require the organisation to pay a financial penalty.',
    '(2) Subsection (1) does not apply to an offence.',
    '(4A) A financial penalty must not exceed $200,000.',
    '(5) Different maximum amounts may be prescribed.',
    '(5A) Annual turnover is ascertained from audited accounts.',
  ].join('\n')
  const zh = [
    '第48J条 （1）在符合第(2)款的前提下，委员会如确信以下事项，可要求支付财务处罚——',
    '（a）某组织违反第3部分；或',
    '（b）某人违反——',
    '（i）第9部分的任何规定；或',
    '（ii）第48B条第(1)款，',
    '（2）第(1)款不适用于犯罪。',
    '（4A）财务处罚不得超过$200,000。',
    '第5款 可规定不同的最高数额。',
    '第5A款 年营业额按经审计账目查明。',
  ].join('\n')
  const pairs = alignBilingualParagraphs(orig, zh, 'Financial penalties')
  const sub2 = pairs.find(([l]) => l.startsWith('(2)'))
  const sub4A = pairs.find(([l]) => l.startsWith('(4A)'))
  const sub5 = pairs.find(([l]) => l.startsWith('(5)'))
  const sub5A = pairs.find(([l]) => l.startsWith('(5A)'))
  assert.ok(sub2 && sub2[1].startsWith('（2）'))
  assert.ok(sub4A && sub4A[1].startsWith('（4A）'))
  assert.ok(sub5 && sub5[1].startsWith('第5款'))
  assert.ok(sub5A && sub5A[1].startsWith('第5A款'))
})

test('subsection-1 barrier prevents multi-section amendment clauses from cross-jumping across inserted sections', () => {
  const orig = [
    '20. In the principal Act, after section 37, insert —',
    '“Civil penalty',
    '37A.—(1) Whenever it appears to the Commissioner that any person contravened a provision.',
    '(2) The court may make an order:',
    '(a) first tier;',
    '(b) second tier.',
    '(3) Despite subsection (2), the court may make an agreed order in',
    'Part 3, 3A or 3B.',
    '25 (4) Nothing prevents an agreement.',
    '“Action not to commence',
    '37B.—(1) An action under section 37A must not be commenced late.',
    '(2) An action must not be commenced after conviction.',
  ].join('\n')
  const zh = [
    '20. 在主体法令中，在第37条之后插入——“民事罚款第37A条——（1）凡专员认为任何人违反规定。',
    '（2）法院可作出命令：',
    '（a）第一档；及（b）第二档。',
    '（3）尽管有第(2)款的规定，法院可就第3编、3A或3B作出约定命令。',
    '(4) 本条不阻止订立协议。',
    '“不得启动诉讼',
    '第37B条——第(1)款 第37A条项下诉讼不得逾期启动。',
    '(2) 定罪后不得启动诉讼。',
  ].join('\n')
  const pairs = alignBilingualParagraphs(orig, zh)
  const row37A4 = pairs.find(([l]) => l.startsWith('(4)'))
  const row37B2 = pairs.find(([l]) => l.startsWith('(2) An action'))
  assert.ok(row37A4 && row37A4[1].startsWith('(4)'))
  assert.ok(row37B2 && row37B2[1].startsWith('(2) 定罪'))
})

test('French lowercase numbered items stay separate while inline French number-unit wraps reflow cleanly', () => {
  const frList = 'Les services doivent :\n(1) être fournis par un prestataire ;\n(2) garantir l’identification.'
  const zhList = '服务必须：\n（1）由服务商提供；\n（2）保证身份识别。'
  const pairs = alignBilingualParagraphs(frList, zhList)
  assert.equal(pairs.length, 3)
  assert.ok(pairs[2][0].startsWith('(2)') && pairs[2][1].startsWith('（2）'))

  const frUnit = 'Véhicule articulé à trois\n(3) essieux : 11 tonnes.'
  assert.equal(reflow(frUnit), 'Véhicule articulé à trois (3) essieux : 11 tonnes.')
})

test('right-paren letter items a)/b)/c) align with （a）/（b）/（c） across EU/SG/VN/TR statutes', () => {
  const orig = [
    'The data subject has the right to obtain confirmation of:',
    'a) the purposes of processing;',
    'b) the categories of personal data concerned;',
    'c) the recipients to whom personal data have been disclosed.',
  ].join('\n')
  const zh = [
    '导语说明',
    '数据主体有权获知以下确认信息：',
    '（a）处理目的；',
    '（b）相关个人数据的类别；',
    '（c）已向其披露个人数据的接收方。',
  ].join('\n')
  const pairs = alignBilingualParagraphs(orig, zh)
  const rowA = pairs.find(([l]) => l.startsWith('a)'))
  const rowB = pairs.find(([l]) => l.startsWith('b)'))
  const rowC = pairs.find(([l]) => l.startsWith('c)'))
  assert.ok(rowA && rowA[1].startsWith('（a）'))
  assert.ok(rowB && rowB[1].startsWith('（b）'))
  assert.ok(rowC && rowC[1].startsWith('（c）'))
})

test('monotone DP preserves (a)-(f) alignment even when cover lines create >20% index offset', () => {
  const orig = [
    'Authorised Version No. 032',
    'Privacy and Data Protection Act 2014',
    'No. 60 of 2014',
    'Authorised Version incorporating amendments',
    '10 February 2025',
    'The Parliament of Victoria enacts:',
    'Part 1—Preliminary',
    '1 Purposes',
    'The purposes of this Act are—',
    '(a) responsible collection of personal information;',
    '(b) remedies for interferences with privacy;',
    '(c) protective data security regime;',
    '(d) monitoring public sector data security;',
  ].join('\n')
  const zh = [
    '授权版本第032号 《个人数据保护法》2014 维多利亚州议会制定：第1编——初步 1 目的 本法之目的为——',
    '(a) 规定负责任地收集个人数据；',
    '(b) 对干扰隐私的行为规定救济；',
    '(c) 建立保护性数据安全制度；',
    '(d) 建立监测公共部门数据安全的制度；',
  ].join('\n')
  const pairs = alignBilingualParagraphs(orig, zh)
  for (const ch of ['a', 'b', 'c', 'd']) {
    const row = pairs.find(([l]) => l.startsWith(`(${ch})`))
    assert.ok(row && row[1].startsWith(`(${ch})`), `expected (${ch}) to stay aligned, got ${JSON.stringify(row)}`)
  }
})

test('Korean circled subsections ①②③, numbered items 1./2., and date tags <修订2009。7。26。> stay aligned', () => {
  const orig = [
    '제48조의2(침해사고의 대응 등) ① 과학기술정보통신부장관은 업무를 수행한다.',
    '1. 정보의 수집ㆍ전파',
    '2. 예보ㆍ경보',
    '② 다음 각 호의 자는 조치를 하여야 한다.<개정 2009. 7. 26., 2013. 3. 23.>',
    '③ 장관은 지원을 요청할 수 있다.',
  ].join('\n')
  const zh = [
    '第48条之2（侵害事故应对等）① 科学技术信息通信部长官执行业务。',
    '1. 信息的收集与传播',
    '2. 预报与警报',
    '② 下列人员应采取措施。<修订2009。\n7。\n26。，2013。\n3。\n23。> ③ 长官可请求支援。',
  ].join('\n')
  const pairs = alignBilingualParagraphs(orig, zh)
  const r1 = pairs.find(([l]) => l.startsWith('1.'))
  const r2 = pairs.find(([l]) => l.startsWith('2.'))
  const sub2 = pairs.find(([l]) => l.startsWith('②'))
  const sub3 = pairs.find(([l]) => l.startsWith('③'))
  assert.ok(r1 && r1[1].startsWith('1.'))
  assert.ok(r2 && r2[1].startsWith('2.'))
  assert.ok(sub2 && sub2[1].startsWith('②'))
  assert.ok(sub3 && sub3[1].startsWith('③'))
})

test('German bare item stubs (1./a)/§), trailing Chinese numbers, and cross-ref guard align 1-to-1', () => {
  const orig = [
    '(5) Alle Einrichtungen gelten nicht für',
    '1.',
    'Parkleuchten,',
    '2.',
    'Fahrtrichtungsanzeiger,',
    '3.',
    'Leuchtzeichen nach',
    '§ 16 Absatz 1 der StVO.',
  ].join('\n')
  const zh = [
    '（5）所有装置不适用于1。',
    '驻车灯，2。',
    '转向指示器，3。',
    '依《道路交通条例》第16条第1款的灯光信号。',
  ].join('\n')
  const pairs = alignBilingualParagraphs(orig, zh)
  const n1 = pairs.find(([l]) => l.startsWith('1.'))
  const n2 = pairs.find(([l]) => l.startsWith('2.'))
  const n3 = pairs.find(([l]) => l.startsWith('3.'))
  assert.ok(n1 && n1[1].startsWith('1.'))
  assert.ok(n2 && n2[1].startsWith('2.'))
  assert.ok(n3 && n3[1].startsWith('3.'))
  assert.ok(!pairs.some(([l]) => l.trim() === '1.' || l.trim().startsWith('§ 16')))
})

test('Polish 1)/2) align with Chinese 1）/（1）, Bengali (ক)/(খ) with （a）/（b）, and SG amending verb guard prevents heading shift', () => {
  const plOrig = 'Art. 25c. Rozstrzygnięcie:\n1) wydaje się po opinii;\n2) podlega ogłoszeniu.'
  const plZh = '第25条 决定：\n1）征求意见后作出；\n2）予以公布。'
  const plPairs = alignBilingualParagraphs(plOrig, plZh)
  assert.ok(plPairs.find(([l]) => l.startsWith('1)'))?.[1].startsWith('1）'))
  assert.ok(plPairs.find(([l]) => l.startsWith('2)'))?.[1].startsWith('2）'))

  const bnOrig = '(১) মূল ধারা। (২) যদি উহা- (ক) প্রেরকের পক্ষে পাঠানো হয়; (খ) স্বয়ংক্রিয়ভাবে প্রেরিত হয়।'
  const bnZh = '（১）主款。（২）如该记录——\n（a）由经授权代表发件人发送；\n（b）由自动方式发送。'
  const bnPairs = alignBilingualParagraphs(bnOrig, bnZh)
  assert.ok(bnPairs.find(([l]) => l.startsWith('(ক)'))?.[1].startsWith('（a）'))
  assert.ok(bnPairs.find(([l]) => l.startsWith('(খ)'))?.[1].startsWith('（b）'))

  const sgOrig = [
    '38. Section 135 of the principal Act is amended by deleting subsection (1) and substituting the following:',
    '“(1) A relevant authorised officer may compound any offence.',
    '(2) On payment of the sum, no further proceedings shall be taken.',
  ].join('\n')
  const sgZh = [
    '第135条的修订',
    '38. 主体法第135条经删除第1款并代以下列内容，予以修订：',
    '“（1）相关授权人员可对任何犯罪进行和解。',
    '（2）缴纳款项后，不再采取进一步程序。',
  ].join('\n')
  const sgPairs = alignBilingualParagraphs(sgOrig, sgZh, 'Amendment of section 135')
  assert.ok(sgPairs[0][0].startsWith('38.') && sgPairs[0][1].includes('38.'))
  assert.ok(sgPairs.find(([l]) => l.startsWith('“(1)'))?.[1].startsWith('“（1）'))
  assert.ok(sgPairs.find(([l]) => l.startsWith('(2)'))?.[1].startsWith('（2）'))
})

test('lowercase English items starting with by/shall/may stay separate, and Polish/Dutch numbered refs to 第1款 never hijack sub:1', () => {
  const enOrig = [
    '(1) A person must not disclose personal data unless —',
    '(a) consent is obtained;',
    '(b) by order of a court of competent jurisdiction;',
    '(c) shall be required under written law.',
  ].join('\n')
  const enZh = [
    '（1）任何人不得披露个人数据，除非——',
    '（a）已取得同意；',
    '（b）依有管辖权法院的命令；',
    '（c）依成文法要求。',
  ].join('\n')
  const enPairs = alignBilingualParagraphs(enOrig, enZh)
  assert.ok(enPairs.find(([l]) => l.startsWith('(b)'))?.[1].startsWith('（b）'))
  assert.ok(enPairs.find(([l]) => l.startsWith('(c)'))?.[1].startsWith('（c）'))

  const plOrig = [
    '1. Operator przekazuje zgłoszenie incydentu.',
    '2. Przepis ust. 1 nie stosuje się do podmiotów wyłączonych.',
    '3. Organ nadzorczy może wydać decyzję na podstawie ust. 1.',
  ].join('\n')
  const plZh = [
    '1. 运营商提交事件报告。',
    '2. 第1款的规定不适用于豁免主体。',
    '3. 监管机关可依据第1款作出决定。',
  ].join('\n')
  const plPairs = alignBilingualParagraphs(plOrig, plZh)
  assert.ok(plPairs.find(([l]) => l.startsWith('1.'))?.[1].startsWith('1.'))
  assert.ok(plPairs.find(([l]) => l.startsWith('2.'))?.[1].startsWith('2.'))
  assert.ok(plPairs.find(([l]) => l.startsWith('3.'))?.[1].startsWith('3.'))
})

test('multilingual iroha (イ/ロ), Quebec degrees (1°/2°), Dutch bare letter stubs, Roman-ordinal pairing, and non-alpha acronyms align cleanly', () => {
  const jpOrig = '一　次に掲げる行為。\nイ　設備攻撃に関する事項。\nロ　攻撃先設備探査に関する事項。'
  const jpZh = '一 下列行为。\n（a）关于设备攻击的事项。\n（b）关于攻击目标设备探査的事项。'
  const jpPairs = alignBilingualParagraphs(jpOrig, jpZh)
  assert.ok(jpPairs.find(([l]) => l.startsWith('イ'))?.[1].startsWith('（a）'))
  assert.ok(jpPairs.find(([l]) => l.startsWith('ロ'))?.[1].startsWith('（b）'))

  const qcOrig = '91. Commet une infraction quiconque :\n1° recueille des renseignements;\n2° omet de déclarer;\n3° contrevient à la loi.'
  const qcZh = '第91条 任何人有下列行为即构成违法：\n（1）收集个人信息；\n（2）未申报事件；\n（3）违反本法。'
  const qcPairs = alignBilingualParagraphs(qcOrig, qcZh)
  assert.ok(qcPairs.find(([l]) => l.startsWith('1°'))?.[1].startsWith('（1）'))
  assert.ok(qcPairs.find(([l]) => l.startsWith('3°'))?.[1].startsWith('（3）'))

  const nlOrig = 'Artikel 53\nDe Dienst geeft een bewijs af indien:\na.\nhet voertuig is gekeurd, en\nb.\nartikel 72\nvoor dat voertuig geldt.'
  const nlZh = '第53条 道路运输局签发证书，条件如下：\n（a）该车辆已接受检验，且\n（b）第72条适用于该车辆。'
  const nlPairs = alignBilingualParagraphs(nlOrig, nlZh)
  assert.ok(nlPairs.find(([l]) => l.startsWith('b.'))?.[1].startsWith('（b）'))

  const pkOrig = '(1) The system shall include:\n(i) security arrangements;\n(ii) concealment of identity;\n(2) Rules apply.'
  const pkZh = '（1）该制度包括：\n（一）特别安保安排；\n（二）隐匿身份；\n（2）适用规则。'
  const pkPairs = alignBilingualParagraphs(pkOrig, pkZh)
  assert.ok(pkPairs.find(([l]) => l.startsWith('(1)'))?.[1].startsWith('（1）'))
  assert.ok(pkPairs.find(([l]) => l.startsWith('(i)'))?.[1].startsWith('（一）'))
  assert.ok(pkPairs.find(([l]) => l.startsWith('(ii)'))?.[1].startsWith('（二）'))
  assert.ok(pkPairs.find(([l]) => l.startsWith('(2)'))?.[1].startsWith('（2）'))
})
