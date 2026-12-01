/**
 * Text taken from PDF gazettes keeps the printed line breaks: a sentence is broken every
 * 60–80 characters, and line numbers of the gazette page (“5”, “30”) sit on lines of their own.
 * For reading, lines that continue a sentence are joined again; a new item of a list, a new
 * paragraph, a heading ending in a colon and a short title line keep their own line.
 * Only the display changes; the stored text and the quotes cited from it are untouched.
 */
// 严禁对 \([A-Z]\) 使用全局 /i：否则会把英文小写子项 “(b) by ...”、“(b) may ...”、“(c) shall ...” 误判为跨行交叉引用而粘回上一行！
const CROSSREF_CONT =
  /^\s*(?:[（(][a-zA-Z0-9]{1,4}[)）]\s*(?:or|and|to|et|ou|à|,|、|或|及|以及)\s*[（(][a-zA-Z0-9]{1,4}[)）]|\([A-Z]\)\s+(?:under|in|of|for|by|with|from|is|are|was|has|have|must|may|shall|who|whom|whose|that|which|where|when)\b|(?:§|Artikel)\s+\d+[A-Za-z]?\s+(?:Absatz|Abs\.|Satz|Nummer|Nr\.|des|der|bis|und|oder|lid|van)\b|(?:artikel|art\.)\s+\d+[A-Za-z]?\b|(?:Article|Art[íi]culo)\s+\(?\d+\)?\s+(?:and\s+Article|of\s+this|de\s+esta)\b)/
const FR_UNIT_AFTER_NUM =
  /^\([0-9]{1,3}\)\s*(?:ans?|mois|jours?|heures?|minutes?|semaines?|pour\s+cent|dirhams?|dinars?|livres?|euros?|dollars?|tonnes?|essieux|roues|places|exemplaires|fois|hours?|days?|months?|years?|weeks?|percent|per\s+cent)\b/i

const ITEM =
  /^\s*[“"«‘'「『]?\s*(?:[a-zA-Zçğıöşüñа-яА-Я0-9٠-٩۰-۹๐-๙০-৯０-９]{1,4}[.)。．]\s|(?:[0-9٠-٩۰-۹๐-๙০-৯０-９]{1,2}[.)°。．]|[a-zA-Zçğıöşüñа-яА-Я]\)|[a-z]\.)\s*$|\d{1,2}의\d{1,2}\.\s|\d{1,3}[A-Za-z]{0,3}\.\s*(?:—+|–+|--+)|[（(](?:[a-zA-Z]{1,4}|[0-9٠-٩۰-۹๐-๙০-৯０-９]{1,3}[A-Za-z]{0,2}|[一二三四五六七八九十]{1,3}|[কখগঘঙচছজঝঞটঠ]|[¢©@])[)）]|\{[a-z]\)\s|\)[0-9]{1,2}\(|[①-⑳]|[가나다라마바사아자차카타파하]\.\s|[イロハニホヘト][\s\u3000]|[-–—−]\s*(?=[A-Za-zÀ-ÿ0-9«"“\u4e00-\u9fff])|[•·▪]\s*|\d+(?:\.\d+)+\s|[一二三四五六七八九十]+[、.]|第\s*[零〇一二三四五六七八九十百0-9]+[A-Za-z]*\s*(?:部分|分部|小节|附表|[编章节篇条款项条條])|附件\s*[零〇一二三四五六七八九十百0-9A-Za-z]+|제\s*\d+(?:조의\d+)?\s*조|§\s*\d+|(?:PART|Division|DIVISION|Chapitre|CHAPITRE|Sous-section|SOUS-SECTION|Section|SECTION|Sec\.|Paragraphe|PARAGRAPHE|ANNEXE|Annexe|Art(?:icle|ículo|igo|ikel|icolo)?\.?|MADDE|Статья|Điều|Pasal|Seksyen)\b|มาตรา(?=\s|$)|\[)/
const END_LATIN = /[.;:!?—]\s*$|(?:[.;][)\]]|\.\d{4})\s*$/
const END_CJK = /[。；：！？）」』】]\s*$/
const SEPARATOR = /^\s*(?:\*\s*)+\s*$/
const MARGIN_NUMBER = /^\s*\d{1,3}\s*$/
const RUNNING_HEADER =
  /^\s*(?:BULLETIN\s+OFFICIEL|JOURNAL\s+OFFICIEL(?:\s+DE\s+LA\s+R[ÉE]PUBLIQUE\s+[A-ZÀ-Ÿ]+)?|GOVERNMENT\s+GAZETTE|官方公报)\s*$/i
const CJK = /[㐀-鿿　-〿＀-￯]/ // 汉字和中文标点

const LEFT_MARGIN_MULTIPLE_OF_5 =
  /^(\s*)(?:[5]|1[05]|2[05]|3[05]|4[05]|5[05])(?:\s+(?=[“"«‘']?(?:[（(][0-9a-zA-Z]{1,4}[)）](?:\s|(?=[\u4e00-\u9fff“"«]))|第\s*[（(]?[0-9]+[A-Za-z]*[)）]?\s*[条款]|\d{1,3}[A-Za-z]{0,3}[.。]\s*[—–-]))|\s*(?=（[0-9a-zA-Z]{1,4}）))/

// 韩文修订日期在中文译文中常写作 <修订2009。\n7。\n26。>，若不先合回一行会被 END_CJK 拆成 8~10 段造成整条下移
function repairBrokenDateTags(text: string): string {
  if (!text || !text.includes('\n')) return text
  return text.replace(
    /([<〈\[](?:修订|新设|全文修订|删除|本条新增|本条新设|本款新设|部分修订|改定|개정|신설|전문개정|본조신설)[^>\n〉\]]{0,24}(?:\d{1,4}[。.,，\s]*\n\s*)+\d{1,4}[。.,，\s]*[>〉\]])/g,
    (m) => m.replace(/\s*\n\s*/g, ''),
  )
}

// 德文等法规的中文译文偶有把款项序号滞留在上一行末尾（“这不适用于1。\n驻车灯，2。\n转向指示器，3。”）：
// 仅在检测到连续递增序号链（k, k+1, ...）时，把滞留行尾的序号移回下一行开头
function shiftTrailingSequentialItemNumbers(lines: string[]): string[] {
  const out = [...lines]
  const trailRe = /^(.*[^\d第年月日条款项编章节])\s*(\d{1,2})[。．]\s*$/
  let i = 0
  while (i < out.length - 1) {
    const m0 = trailRe.exec(out[i])
    if (!m0) {
      i += 1
      continue
    }
    const startNum = Number(m0[2])
    if (startNum < 1 || startNum > 20) {
      i += 1
      continue
    }
    // 向前探查连续递增的滞留序号（如 1。 -> 2。 -> 3。）
    let runEnd = i
    let expected = startNum
    while (runEnd < out.length - 1) {
      const m = trailRe.exec(out[runEnd])
      if (!m || Number(m[2]) !== expected || !m[1].trim()) break
      runEnd += 1
      expected += 1
    }
    if (runEnd - i >= 2) {
      for (let k = runEnd - 1; k >= i; k--) {
        const mk = trailRe.exec(out[k])
        if (!mk) continue
        out[k] = mk[1].trimEnd()
        out[k + 1] = `${mk[2]}. ${out[k + 1].trimStart()}`
      }
      i = runEnd
    } else {
      i += 1
    }
  }
  return out
}

export function reflow(text: string): string {
  if (!text || !text.includes('\n')) return text || ''
  const prepped = repairBrokenDateTags(text)
  const lines = prepped
    .split('\n')
    .filter((l) => !MARGIN_NUMBER.test(l) && !RUNNING_HEADER.test(l))
    .map((l) => l.replace(LEFT_MARGIN_MULTIPLE_OF_5, '$1'))
  const out: string[] = []
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '')
    const prev = out[out.length - 1]
    if (prev === undefined || !line.trim() || !prev.trim()) {
      out.push(line)
      continue
    }
    if (SEPARATOR.test(prev) && SEPARATOR.test(line)) {
      out[out.length - 1] = `${prev.trim()} ${line.trim()}`
      continue
    }
    if (SEPARATOR.test(prev) || SEPARATOR.test(line)) {
      out.push(line)
      continue
    }
    // 行尾的断字连字符（“informa-” + “tion.”）：两边都是小写字母时合回一个词，去掉连字符
    if (/[a-z]-$/.test(prev) && /^[a-z]/.test(line.trim())) {
      out[out.length - 1] = prev.slice(0, -1) + line.trim()
      continue
    }
    // 未闭合的修订日期标签（如 <修订2013。 + 3。 + 23。> 或 [全文修订2008。 + 6。 + 13。]）绝不拆行
    if (
      (/(?:[<〈][^>〉]*|\[[^\]]*)$/.test(prev) &&
        /^\s*\d{1,4}(?:[。.,，\s]+\d{1,4})*[。.,，\s]*(?:[>〉\]].*)?$/.test(line)) ||
      (/^\s*\d{1,2}[。.,，\s]*[>〉\]]\s*$/.test(line) && /\d[。.,，]\s*$/.test(prev))
    ) {
      out[out.length - 1] = prev + line.trim()
      continue
    }
    const cjk = CJK.test(prev.slice(-1)) || CJK.test(line.trim().charAt(0))
    // 独立成行的连接词（如分号换行后的 “and” / “or”）或跨行残尾（“第(1)(b)段所述。”）并回上一段，防止错位占行
    if (
      /^\s*(?:and|or|et|ou|以及|或者|或|及)\s*$/i.test(line) ||
      /^第\s*[（(][0-9]+[)）](?:[（(][a-zA-Z0-9]+[)）])*[段款]所述[。.]?\s*$/.test(line.trim())
    ) {
      const g = cjk ? '' : ' '
      out[out.length - 1] = prev + g + line.trim()
      continue
    }
    // 未闭合的括号续行（如 “Section 29 (except” + “subsection (3))”）合回同一行，避免对照表行号整体偏移
    if (
      !cjk &&
      /\([^)\n]{1,40}$/.test(prev) &&
      /^[a-z(]/.test(line.trim()) &&
      !ITEM.test(line)
    ) {
      out[out.length - 1] = prev + ' ' + line.trim()
      continue
    }
    const ended = cjk ? END_CJK.test(prev) || END_LATIN.test(prev) : END_LATIN.test(prev)
    const shortTitle = !cjk && prev.trim().length < 40 && !/[a-z,]$/.test(prev.trim())
    const shortCjk =
      cjk &&
      prev.trim().length <= 28 &&
      !/^\s*(?:[（(][a-zA-Z0-9ivxlcdmIVXLCDM]+[)）]|[-–—−•·▪]|[①-⑳])/.test(prev)
    const caps = (t: string) =>
      /^[A-ZÀ-Ÿ0-9\s\-–—.:()°']+$/.test(t.trim()) &&
      /[A-Z]{2,}/.test(t) &&
      !/[.;,]$/.test(t.trim()) // 全大写的标题行（PART II、目录项），排除带书名号或句末分号的跨行词组
    const isItemLine =
      ITEM.test(line) && !FR_UNIT_AFTER_NUM.test(line.trim()) && !CROSSREF_CONT.test(line.trim())
    if (ended || isItemLine || shortTitle || shortCjk || caps(line) || caps(prev)) {
      out.push(line)
      continue
    }
    const glue = cjk && CJK.test(prev.slice(-1)) && CJK.test(line.trim().charAt(0)) ? '' : ' '
    out[out.length - 1] = prev + glue + line.trim()
  }
  return out.join('\n')
}

const CN_DIGITS: Record<string, number> = {
  零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4,
  五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
}

const ROMAN_VAL: Record<string, number> = {
  I: 1, V: 5, X: 10, L: 50, C: 100, D: 500, M: 1000,
}

function normOrd(raw: string): string {
  const s = (raw || '').trim().replace(/^[(\uff08]|[)\uff09]$/g, '').trim()
  if (!s) return s
  if (/^(?:premier|premi[eè]re|1er|1[eè]re|الأول|الأولى|first)$/i.test(s)) return '1'
  if (/^\d+$/.test(s)) return String(Number(s))
  if (/^[IVXLCDM]+$/i.test(s)) {
    const up = s.toUpperCase()
    let total = 0
    for (let i = 0; i < up.length; i++) {
      const cur = ROMAN_VAL[up[i]] || 0
      const nxt = ROMAN_VAL[up[i + 1]] || 0
      total += cur < nxt ? -cur : cur
    }
    if (total > 0) return String(total)
  }
  if (/^[零〇一二两三四五六七八九十百]+$/.test(s)) {
    let total = 0
    let cur = 0
    for (const ch of s) {
      if (ch === '百') {
        total += (cur || 1) * 100
        cur = 0
      } else if (ch === '十') {
        total += (cur || 1) * 10
        cur = 0
      } else {
        cur = CN_DIGITS[ch] ?? 0
      }
    }
    total += cur
    if (total > 0) return String(total)
  }
  return s.toLowerCase()
}

function splitInlineSubclauses(text: string): string {
  if (!text) return ''
  // 当译文或原文把导语破折号/冒号后的首个款项或定义连在同一行（如“除文意另有所指外——“上诉秘书”指…”、“符合下列条件：（一）…”）时拆开；
  // 绝不拆开条号前缀（如“8.––(1)”、“第8条——(1)”）
  return text
    .split('\n')
    .map((ln) =>
      /(?:第\s*[0-9零〇一二三四五六七八九十百]+[A-Za-z]*\s*条|\b\d{1,3}[A-Za-z]{0,3}\s*[.。]|\b\d{1,3}[A-Z]{1,3}\b)\s*(?:[^。\n；;：（(]{0,28}?[.。]?\s*)?(?:——|––|--|[—–.:：])+\s*[（(]1[)）]/.test(
        ln,
      )
        ? ln.replace(
            /(?<=[A-Za-zÀ-ÿ]{2}|[\u4e00-\u9fff]{2})\s*(——|[：:—–])\s*(?:(?:[5]|1[05]|2[05]|3[05]|4[05]|5[05])\s*)?(?=[（(](?:[a-zA-Z]|[一二三四五六七八九十]{1,3})[)）]\s*[^\s)）])/g,
            '$1\n',
          )
        : ln.replace(
            /(?<=[A-Za-zÀ-ÿ]{1}|[\u4e00-\u9fff]{1})\s*(——|[：:—–])\s*(?:(?:[5]|1[05]|2[05]|3[05]|4[05]|5[05])\s*)?(?=[（(](?:[0-9٠-٩۰-۹๐-๙০-৯]{1,2}[A-Za-z]{0,2}|[a-zA-Z]|[一二三四五六七八九十]{1,3})[)）]\s*[^\s)）])/g,
            '$1\n',
          ),
    )
    .join('\n')
    .replace(
      /(?<=(?:insert|substitute|插入|取代|替换为|替代为|改为|代以|如下))\s*(——|[—–:])\s*(?=[“"«])/gi,
      '$1\n',
    )
    // 句末紧跟行内款号或括号款号（含孟加拉语 “(১)/(২)” 及方括号修订 “[（১）”）：保护“见(1)款/项/目/条/的”等句内交叉引用
    .replace(
      /([。！？；;\]】])\s*(?:(?:[5]|1[05]|2[05]|3[05]|4[05]|5[05])\s+)?(?=(?:\[?[（(][0-9٠-٩۰-۹๐-๙০-৯０-９]{1,2}[A-Za-z]{0,2}[)）](?![款项目条年月日的])|第\s*[（(]?[0-9]{1,2}[A-Za-z]{0,2}[)）]?\s*款)(?:\s|(?=[\u4e00-\u9fff“"«A-Za-z\[]))(?![、,，;；]))/g,
      '$1\n',
    )
    // 句末或冒号后紧跟行内新条头/新编章节（如泰语/中文“……公布。第๑๑条 ……”、“……增补之款：第73条之二——”、“。第编 ... 第๑๙条”）拆分为独立行
    .replace(
      /([。！？；;：:])\s*(?=第\s*[0-9٠-٩۰-۹๐-๙০-৯一二三四五六七八九十百]*[A-Za-z]*\s*(?:条(?:之[一二三四五六七八九十])?|[编章节])(?:\s|——|(?=[\u4e00-\u9fff（(])))/g,
      '$1\n',
    )
    // 泰语中文译文句内紧跟新泰文数字条号（如“第节 一般规定 第๑๙条”）拆分
    .replace(
      /(?<=[\u4e00-\u9fff])\s+(?=第\s*[๐-๙]+\s*条(?:\s|(?=[\u4e00-\u9fff（(])))/g,
      '\n',
    )
    // 分号、冒号、破折号或逗号+连接词后紧跟字母子项（含 OCR 括号变体 (e} / (¢) / {a) / 且(b) / ：a) / ，b) / 或（ঝ））拆分为独立行
    .replace(
      /((?:；\s*(?:或|及|以及|和|且|并)?|，\s*(?:以及|或|且)|[：:]|——|;\s*(?:or|and)?|,\s*(?:or|and)|-\s*))\s*(?:(?:[5]|1[05]|2[05]|3[05]|4[05]|5[05])\s+)?(?=(?:[（({][a-z¢কখগঘঙচছজঝঞটঠ][)）}]|[a-z]\))(?:\s|(?=[\u4e00-\u9fffA-Za-z“"«]))(?![、,，;；项款目的]))/g,
      '$1\n',
    )
    // 中文逗号后直接接右括号字母项（当同行以字母项开头或含 “：a)” 列表头，如 “a) ……，b) ……，c) ……”，防误拆已断行条款）
    .split('\n')
    .map((ln) =>
      /(?:^\s*[a-z]|[：:]\s*a)[)）]\s*/.test(ln)
        ? ln.replace(/(，)\s*(?=[b-z][)）]\s*[\u4e00-\u9fffA-Za-z(（])/g, '$1\n')
        : ln,
    )
    .join('\n')
    // 中文句末“且(b)/(c)”换行（澳大利亚塔州法规等）
    .replace(
      /(?<=；)\s*(?=且\s*[（(][a-z][)）])/g,
      '\n',
    )
    // 韩/日/中法规行内圆圈款号 ① ② ③ ④ 拆分（含修订尖括号 > 后的 ② ③）
    .replace(
      /([。！？；;.>〉\]])\s*(?=[①-⑳]\s*\S)/g,
      '$1\n',
    )
    .replace(
      /(?<=[\u4e00-\u9fff\uac00-\ud7af）)])\s+(?=[②-⑳]\s*\S)/g,
      '\n',
    )
    // 韩文行内 목(가. 나. 다.)、N의M. 项与中文行内（一）（二）（三）、N的M.、a. 中文 b. 中文 拆分
    .replace(
      /(?<=[\uac00-\ud7af.>》)」）])\s+(?=(?:[가나다라마바사아자차카타파하]\.|\d{1,2}의\d{1,2}\.)\s+\S)/g,
      '\n',
    )
    .replace(
      /([。；;])\s*(?=[（(][二三四五六七八九十][)）](?![项款目的]))/g,
      '$1\n',
    )
    .replace(
      /([。；;>〉])\s*(?=\d{1,2}的\d{1,2}[。.]\s*[\u4e00-\u9fff])/g,
      '$1\n',
    )
    .replace(
      /(?<=[\u4e00-\u9fff])\s+(?=[b-z]\.\s+[\u4e00-\u9fff])/g,
      '\n',
    )
    // 孟加拉语行内字母项 (ক)/(খ)/(গ) 与泰语行内条头 มาตรา 拆分
    .replace(
      /(?<=[\u0980-\u09ff\-—:;,।])\s*(?=\([কখগঘঙচছজঝঞটঠ]\)\s*\S)/g,
      '\n',
    )
    .replace(
      /(?<=[\u0e00-\u0e7f)）0-9๐-๙])\s+(?=มาตรา\s*[0-9๐-๙]+(?:\s|$))/g,
      '\n',
    )
    .replace(
      /(?<=[A-Za-zÀ-ÿ]{3}|[\u4e00-\u9fff]{2})\s*(——|––|--|—)\s*(?=[“"«][^”"»\n]{1,50}[”"»]\s*(?:指|是指|包括|具有|means\b|désigne\b|signifie\b))/gi,
      '$1\n',
    )
    .split('\n')
    .map((ln) => {
      let s = ln
      if (/^\s*[（(]1[)）]\s+\S/.test(s) && /[（(]2[)）]\s+\S/.test(s)) {
        s = s.replace(/([,，;；])\s*(?=[（(][2-9][)）]\s+\S)/g, '$1\n')
      }
      // 行内连续字母子项 “（a）... （b）... （c）...” 拆分为独立行（如韩/德/西译文单行排布）
      if (/[（(]a[)）]\s*\S/.test(s) && /[（(]b[)）]\s*\S/.test(s)) {
        s = s.replace(/(?<=\S)\s+(?=[（(][b-z][)）]\s*[^\s)）])/g, '\n')
      }
      // 行内连续数字序号项 “1．... 2．... 3．...” 或 “1. ... 2. ... 3. ...” 拆分为独立行
      if (/(?:^|[\s：:])1[.．]\s*\S/.test(s) && /[,，;；。]\s*2[.．]\s*\S/.test(s)) {
        s = s.replace(/([,，;；。]\s*(?:以及|或|和|及)?)\s*(?=[2-9][.．]\s*[^\s\d.．])/g, '$1\n')
      }
      return s
    })
    .join('\n')
}

const BARE_ARTICLE_STUB =
  /^(?:(?:Art(?:icle|ículo|igo|ikel|icolo)?|ART|Section|SECTION|Sec|SEC|Reg(?:ulation)?|MADDE|Статья|Ст|Điều|Pasal|Seksyen)\.?\s*(?:premier|1er|\d+[A-Za-z°ºo]*)(?:\s*(?:bis|ter|quater))?\.?|§\s*\d+[A-Za-z]*|\d+[A-Za-z]*\.(?:––|—|--|–|-)?|الفصل\s*(?:الأول|\(?\d+\)?)|المادة\s*(?:الأولى|\(?\d+\)?)|มาตรา\s*[0-9๐-๙]+|제\s*\d+(?:조의\d+)?\s*조|第\s*[0-9零〇一二三四五六七八九十百]+\s*[条條](?:\s*之[一二三四五六七八九十0-9]+)?)\s*[.:。—–\-]*$/

const BARE_CHAPTER_STUB =
  /^(?:Chapitre\s+(?:premier|[IVXLCDM]+|\d+)|PART\s+(?:[IVXLCDM]+|\d+)|第\s*[0-9零〇一二三四五六七八九十百]+\s*[章编編])\s*[.:—–\-]*$/i

// 孤立成行的款号/子项标号（如 “(1)\nThe Commission...”、“a)\nland-...”、“b.\nartikel 72...”、“1.\nParkleuchten”、“（e）\n...”）：粘回其后正文行
const BARE_ITEM_STUB =
  /^(?:[（(](?:[0-9٠-٩۰-۹๐-๙০-৯０-９]{1,2}[A-Za-z]?|[a-zA-Z]{1,4}|[一二三四五六七八九十]{1,3}|[কখগঘঙচছজঝঞটঠ])[)）]|\)[0-9]{1,2}\(|[a-zA-Zçğıöşüñа-яА-Я]\)|[a-z]\.|[0-9٠-٩۰-۹๐-๙০-৯０-９]{1,2}[.)°。．]|[①-⑳])\s*$/

function glueBareArticleStubs(lines: string[]): string[] {
  const out: string[] = []
  for (let i = 0; i < lines.length; i++) {
    const cur = lines[i]
    if (
      BARE_ARTICLE_STUB.test(cur) &&
      i + 1 < lines.length &&
      !BARE_ARTICLE_STUB.test(lines[i + 1]) &&
      !/^[（(][a-zA-Z]{1,3}[)）]/.test(lines[i + 1])
    ) {
      out.push(`${cur} ${lines[i + 1]}`)
      i += 1
    } else if (
      BARE_ITEM_STUB.test(cur) &&
      i + 1 < lines.length &&
      !BARE_ITEM_STUB.test(lines[i + 1]) &&
      !BARE_ARTICLE_STUB.test(lines[i + 1])
    ) {
      out.push(`${cur} ${lines[i + 1]}`)
      i += 1
    } else if (BARE_CHAPTER_STUB.test(cur) && i + 1 < lines.length && !anchorKey(lines[i + 1])) {
      out.push(`${cur} — ${lines[i + 1]}`)
      i += 1
    } else {
      out.push(cur)
    }
  }
  return out
}

function parasFromReflow(text: string): string[] {
  const reflowed = reflow(splitInlineSubclauses(text || ''))
  const rawLines = shiftTrailingSequentialItemNumbers(
    reflowed
      .split(/\n+/)
      .map((x) => x.trim())
      .filter(Boolean),
  )
  return glueBareArticleStubs(rawLines)
}

const ABJAD_ORD: Record<string, string> = {
  أ: '1', ا: '1', ب: '2', ج: '3', د: '4', هـ: '5', ه: '5', و: '6', ز: '7', ح: '8', ط: '9', ي: '10',
}

const CYR_ALPHA: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ж: 'zh', з: 'z', и: 'i', к: 'k', л: 'l', м: 'm',
}

const BN_ALPHA: Record<string, string> = {
  ক: 'a', খ: 'b', গ: 'c', ঘ: 'd', ঙ: 'e', চ: 'f', ছ: 'g', জ: 'h', ঝ: 'i', ঞ: 'j', ট: 'k', ঠ: 'l',
}

const KO_ORD: Record<string, string> = {
  가: '1', 나: '2', 다: '3', 라: '4', 마: '5', 바: '6', 사: '7', 아: '8', 자: '9', 차: '10',
}

const JP_ALPHA: Record<string, string> = {
  イ: 'a', ロ: 'b', ハ: 'c', ニ: 'd', ホ: 'e', ヘ: 'f', ト: 'g',
}

const ROMAN_TO_ORD: Record<string, string> = {
  i: '1', ii: '2', iii: '3', iv: '4', v: '5', vi: '6', vii: '7', viii: '8', ix: '9', x: '10',
  xi: '11', xii: '12', xiii: '13', xiv: '14', xv: '15', xvi: '16', xvii: '17', xviii: '18', xix: '19', xx: '20',
}

const ALPHA_TO_ORD: Record<string, string> = {
  a: '1', b: '2', c: '3', d: '4', e: '5', f: '6', g: '7', h: '8', i: '9', j: '10',
}

// 孟加拉语子项 ক/খ/চ/ছ/জ 译文常按音译作 (k)/(kh)/(c)/(ch)/(j)，与按序映射 a/b/f/g/h 双向兼容
const BN_PHONETIC_PAIRS = new Set(['a:k', 'k:a', 'b:kh', 'kh:b', 'f:c', 'c:f', 'g:ch', 'ch:g', 'h:j', 'j:h'])

const DIGIT_BASES: [number, number][] = [
  [0x0660, 0x0669], // Arabic-Indic ٠-٩
  [0x06f0, 0x06f9], // Extended Arabic-Indic ۰-۹
  [0x0e50, 0x0e59], // Thai ๐-๙
  [0x09e6, 0x09ef], // Bengali ০-৯
  [0xff10, 0xff19], // Fullwidth ０-９
]

function asciiDigits(raw: string): string {
  if (!raw) return ''
  let out = ''
  for (let i = 0; i < raw.length; i++) {
    const code = raw.charCodeAt(i)
    let mapped = ''
    for (const [lo, hi] of DIGIT_BASES) {
      if (code >= lo && code <= hi) {
        mapped = String(code - lo)
        break
      }
    }
    out += mapped || raw[i]
  }
  return out
}

function circledDigitToNum(ch: string): string | null {
  if (!ch) return null
  const code = ch.charCodeAt(0)
  if (code >= 0x2460 && code <= 0x2473) return String(code - 0x2460 + 1)
  return null
}

function normSecId(raw: string): string {
  let s = asciiDigits((raw || '').trim())
    .replace(/^[(\uff08]|[)\uff09.]$/g, '')
    .replace(/\s*之二$/, 'bis')
    .replace(/\s*之三$/, 'ter')
    .replace(/\s*之四$/, 'quater')
    .replace(/\s*(?:조의|之)\s*(\d+)$/, '-$1')
    .replace(/[\s.–]+/g, '')
  // 西/葡序数条号（Artículo 1o. / Artigo 1.º / 2°）归并为纯数字 1 / 2
  const mOrd = /^0*(\d+)(?:[º°]|o(?=$))$/i.exec(s)
  if (mOrd && /[º°]$/.test(s)) return String(Number(mOrd[1]))
  const mKo = /^0*(\d+)-0*(\d+)$/.exec(s)
  if (mKo) return `${Number(mKo[1])}-${Number(mKo[2])}`
  const m = /^0*(\d+)([A-Za-z]*)$/.exec(s)
  if (m) return `${Number(m[1])}${m[2].toLowerCase()}`
  return normOrd(s)
}

function anchorKey(line: string): string | null {
  const rawTrim = line.trim()
  if (/^(?:\*\s*)+$/.test(rawTrim)) return `sep:${rawTrim.replace(/\s+/g, '')}`
  // 剥离修订法案引文开头的引号（如 “18L.—(1) 或 “第18L条 （1）），但保留词汇定义行 “xxx”指 的引号供下方 def:* 识别
  const s = /^[“"«‘'「『]+\s*(?:(?:Art|Reg|Section|Chapitre|PART|§|제|\d+[A-Za-z]*[.。]|[A-Za-zÀ-ÿ\u4e00-\u9fff,.'’\-\s]{0,50}?(?:\d+[A-Za-z]*[.。]\s*[—–-]|第\s*[(\uff08]?[0-9零〇一二三四五六七八九十百])|[（(][0-9a-zA-Z一二三四五六七八九十]|[①-⑳]))/i.test(
    rawTrim,
  )
    ? rawTrim.replace(/^[“"«‘'「『]+\s*/, '')
    : rawTrim

  // 条号/附表段号后紧跟首款编号（如 “8.––(1) Subject...” / “2 (1) The definitions...” / “Pasal 3 (1)” / “Civil penalty 37A.—(1)” / “第110A条 关联司机的一般暂停——第(1)款” / “제22조 ① ...”）
  // 严禁把以 (a)/(2) 开头的款项内交叉引用，或如波兰/荷兰译文 “2. 第1款的规定不适用于”、“6. 如果运营商除第1款外” 这类正文首句提及“第1款”的数字项误判为 secsub:sub:1！
  let m =
    /^(?![（(][0-9a-zA-Z一二三四五六七八九十]{1,4}[)）])([A-Za-zÀ-ÿ\u4e00-\u9fff（）(),.'’“”"—–/\-\s]{0,180}?\s*(?:(?:5|10|15|20|25|30|35)\s+)?)?(?:(?:Art(?:icle|ículo|igo|ikel|icolo)?|ART|Reg(?:ulation)?|Section|Pasal|§)\.?\s*(\d+[A-Za-z]*)|(\d+[A-Za-z]*)[.。](?=\s*(?:––|--|——|[—–\-])*\s*[（(](?:1|一|a|A)[)）])|(\d{1,3}[A-Z]{1,3})(?=\s*[\u4e00-\u9fff]{0,8}\s*(?:—+|–+|——))|(\d{1,3})(?=\s+[（(]1[)）]\s+\S)|제\s*(\d+(?:조의\d+)?)\s*조(?:\([^)\n]{1,40}\))?|第\s*[（(]?([0-9零〇一二三四五六七八九十百]+[A-Za-z]*(?:\s*(?:[-–]\s*bis\.?|之[一二三四0-9]+))?)[)）]?\s*[条條])\s*(?:(?:[^。\n；;：（(]{0,28}?[.。]?\s*(?:––|--|——|[—–\-]+)\s*)|(?:[.:：—–\-]*\s*))(?:[（(](1|一|a|A)[)）]|第\s*[（(]?(1|一)[)）]?\s*[款项]|(①))(?:\s|$|[^\w])/.exec(
      s,
    )
  if (
    m &&
    !/(?:根据|依据|按照|违反|遵守|所述|所指|规定|行使|删除|废止|修订|修改|替代|取代|插入|\b(?:under|pursuant\s+to|in\s+accordance\s+with|deleting|amending|repealing|substituting|inserting)\b)/i.test(
      (m[1] || '') + ' ' + m[0].slice(0, m[0].length - (m[8] || m[9] || m[10] || '').length),
    )
  ) {
    const sec = normSecId(m[2] || m[3] || m[4] || m[5] || m[6] || m[7])
    const subRaw = m[8] || m[9] || m[10]
    const subKey = /^[aA]$/.test(subRaw) ? `alpha:${subRaw.toLowerCase()}` : 'sub:1'
    return `secsub:${sec}:${subKey}`
  }

  // 内嵌章节/小节/附件标题锚点（注意区分全大写标题 PART 3 与句中交叉引用 Part 3, 3A...）
  m = /^(?:(?:Chapitre|CHAPITRE|Hoofdstuk|HOOFDSTUK|Capítulo|CAPÍTULO|Kapitel|KAPITEL|Rozdział)\s+(premier|PREMIER|[IVXLCDM]+|\d+)|PART\s+([IVXLCDM]+|\d+[A-Za-z]*)|第\s*([0-9零〇一二三四五六七八九十百]+[A-Za-z]*)\s*(?:章|编|編|部分))(?:\b|\s|$|[.:—–\-：])/.exec(s)
  if (m && !/[.;。；]$/.test(s) && !/\b(?:or|and|regardless|punishable|under)\b/i.test(s)) {
    return `chap:${normSecId(m[1] || m[2] || m[3])}`
  }
  m = /^(?:Sous-section\s+(premi[eè]re|1er|\d+)|Paragraphe\s+(premier|1er|\d+)|第\s*([0-9零〇一二三四五六七八九十百]+)\s*小节)(?:\b|\s|$|[.:—–\-：])/i.exec(s)
  if (m) return `subsec:${normOrd(m[1] || m[2] || m[3])}`
  m = /^(?:Section\s+(premi[eè]re|1er|[IVXLCDM]+|\d+)|第\s*([0-9零〇一二三四五六七八九十百]+)\s*[节節])(?:\b|\s|$|[.:—–\-：])/i.exec(s)
  if (m) return `sec:${normOrd(m[1] || m[2])}`
  m = /^(?:ANNEXE\s*(?:n°\s*)?([IVXLCDM]+|\d+|l)|附件\s*([0-9零〇一二三四五六七八九十百]+))(?:\b|\s|$|[.:—–\-：])/i.exec(s)
  if (m) {
    const raw = (m[1] || m[2] || '').replace(/^l$/, '1')
    return `annex:${normOrd(raw)}`
  }

  // 内嵌条号锚点（多语种：Art./Article/Artículo/Artigo/Artikel/Articolo/§/MADDE/Статья/Điều/Pasal/Seksyen/มาตรา/الفصل/المادة/제N조/第N条）
  // 排除德/荷句中交叉引用（如 “Artikel 6 Absatz 4 der Verordnung...”、“§ 12 des eID-Karte-Gesetzes”）
  // 裸数字序号 “1. ... / 2. ...” 统一由下方 n:N 处理，避免中文 “1. 中文” 落入 art:1 而韩/阿/俄/瑞 “1. ...” 落入 n:1 造成跨语种失配！
  if (!CROSSREF_CONT.test(s)) {
    m =
      /^(?:(?:Art(?:icle|ículo|igo|ikel|icolo)?|ART|Section|Sec|SEC|Reg(?:ulation)?|MADDE|Статья|Ст|Điều|Pasal|Seksyen)\.?\s*[（(]?(premier|1er|\d+[A-Za-z]*(?:[-\s–]*(?:bis|ter|quater))?(?:[°º]|o(?=\.))?)\.?[)）]?|§\s*(\d+[A-Za-z]*)|الفصل\s*(الأول|\(?[0-9٠-٩]+\)?)|المادة\s*(الأولى|\(?[0-9٠-٩]+\)?)|มาตรา\s*([0-9๐-๙]+)|제\s*(\d+(?:조의\d+)?)\s*조|第\s*[（(]?([0-9零〇一二三四五六七八九十百๐-๙]+[A-Za-z]*(?:[-\s–]*(?:bis|ter|quater)\.?)?)[)）]?\s*[条條](?:\s*(?:之[一二三四五六七八九十0-9]+|bis))?)(?:\s|$|[.:。—–\-：،,（(]|(?=[\u4e00-\u9fff]))/i.exec(
        s,
      )
    if (m) {
      let rawArt = m[1] || m[2] || m[3] || m[4] || m[5] || m[6] || m[7] || ''
      // 西班牙宪法 Artículo 1o. / 2o. -> 1 / 2
      if (/^\d+o$/i.test(rawArt) && /^Art[íi]culo/i.test(s)) {
        rawArt = rawArt.slice(0, -1)
      }
      if (rawArt) return `art:${normSecId(rawArt)}`
    }
  }

  // 英/澳/加无点条标题行（如 “22 Application of the GDPR...”、“23 就与the GDPR...”）
  m = /^(\d{1,3}[A-Z]{0,2})\s+(?=[A-Z\u4e00-\u9fff])[^。.;；]{2,90}$/.exec(s)
  if (m && !/^(?:19|20)\d{2}$/.test(m[1]) && !/[。.;；]$/.test(s)) {
    return `art:${normSecId(m[1])}`
  }

  // 圆圈款号 ①–⑳（韩文/日文/中文法规款号，归入 sub:1..20）
  const cNum = circledDigitToNum(s.charAt(0))
  if (cNum) {
    return `sub:${cNum}`
  }

  // 中文显式“第N款 / 第(N)款 / 第4A款”与数字括号款号 (1), （1）, (4A), （4A）, 以色列倒括号 )1( 统一为 sub:N（严格与罗马字目 (i)/(ii) 隔离！）
  m = /^第\s*[（(]?([0-9零〇一二三四五六七八九十百]+[A-Za-z]{0,2})[)）]?\s*款(?:\s|$|[.:。—–\-：，,])/.exec(s)
  if (m) {
    return `sub:${normSecId(m[1])}`
  }
  m = /^[（(]([0-9٠-٩۰-۹๐-๙০-৯０-９]{1,2}[A-Za-z]{0,2})[)）](?:\s+|$|(?=[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0e00-\u0e7f\u0600-\u06ff“"«]))(?![、,，;；.)）])/.exec(
    s,
  )
  if (m && !FR_UNIT_AFTER_NUM.test(s)) {
    return `sub:${normSecId(m[1])}`
  }
  m = /^\)([0-9]{1,2})\((?:\s|$)/.exec(s)
  if (m) {
    return `sub:${normSecId(m[1])}`
  }

  // 字母或罗马数字子项 (a), （a）, (i), (ii), (iv), (v), (aa), (db) 及右括号式 a), b), ç), 俄文 а), б)
  // 严禁把全大写/首字母大写缩写括注（如 (EU)、(UE)、(ASTM)、(AGL)、(Cour)、(EC)、(F) 加拿大法语标记）误判为字母子项！
  m = /^[（(]([a-zA-Z]{1,5})[)）](?:\s|$|[^\w])/.exec(s)
  if (m) {
    const tok = m[1]
    const isSingle = tok.length === 1
    const isLowerRoman = /^[ivxlc]{1,5}$/.test(tok)
    const isLowerDouble = /^[a-z]{2}$/.test(tok)
    // 单字母允许 (a)-(z)/(A)-(Z)（但排除加拿大法文标记 “（F）” 后紧跟中文标题词且无标点分隔），多字母仅限小写罗马数字或双小写字母 (aa)/(db)
    const isCaFrenchTag = tok === 'F' && /^（F）[\u4e00-\u9fff]/.test(s)
    if ((isSingle && !isCaFrenchTag) || isLowerRoman || isLowerDouble) {
      return `alpha:${tok.toLowerCase()}`
    }
  }
  m = /^([a-zA-Zçğıöşüñ]{1,4})\)(?:\s+|$|(?=[\u4e00-\u9fff“"«]))/.exec(s)
  if (m) {
    return `alpha:${m[1].toLowerCase()}`
  }
  m = /^([а-яА-Я])\)(?:\s+|$)/.exec(s)
  if (m && CYR_ALPHA[m[1].toLowerCase()]) {
    return `alpha:${CYR_ALPHA[m[1].toLowerCase()]}`
  }
  // 孟加拉语括号子项 (ক)/(খ)/(গ) -> alpha:a/b/c
  m = /^[（(]([কখগঘঙচছজঝঞটঠ])[)）](?:\s|$|[^\w])/.exec(s)
  if (m && BN_ALPHA[m[1]]) {
    return `alpha:${BN_ALPHA[m[1]]}`
  }
  // 荷兰/韩国/德语单小写字母带句点项 a. / b. / c. 及日文法条片假名分项 イ/ロ/ハ/ニ（排除德语 z. B.、英文 s. 20 / p. 5 / v. 等缩写）
  m = /^([a-n])\.\s+(?!B\.|\d)(?=\S)/.exec(s)
  if (m) {
    return `alpha:${m[1]}`
  }
  m = /^([イロハニホヘト])[\s\u3000]+(?=\S)/.exec(s)
  if (m && JP_ALPHA[m[1]]) {
    return `alpha:${JP_ALPHA[m[1]]}`
  }

  // 中文（一）（二）、阿文 أ- ب-、韩文 가. 나. 分项
  m = /^[（(]([一二三四五六七八九十]{1,3})[)）](?:\s|$|[^\w])/.exec(s)
  if (m) return `orditem:${normOrd(m[1])}`
  m = /^(هـ|[أابجدهوزحطي])\s*[-–).]\s*(?=\S)/.exec(s)
  if (m && ABJAD_ORD[m[1]]) return `orditem:${ABJAD_ORD[m[1]]}`
  m = /^([가나다라마바사아자차])\.\s*(?=\S)/.exec(s)
  if (m && KO_ORD[m[1]]) return `orditem:${KO_ORD[m[1]]}`

  // 1)/1）/1° 与 1./1．/1。/一、 区分：波兰/俄语 1) 及法语/魁北克 1° 统一归入 pnum:N，中文常译为 （1）/1）/1°
  m = /^([0-9٠-٩۰-۹๐-๙০-৯０-９]{1,2})(?:[)）]|°)(?:\s+|$|(?=[\u4e00-\u9fff“"«]))/.exec(s)
  if (m) return `pnum:${normSecId(m[1])}`
  m = /^([0-9٠-٩۰-۹๐-๙০-৯０-９]{1,2})(?:\.[º°o]|[.。．]\s*(?:[-–—−]\s*)?|[-–—−]\s*)(?=\S)/.exec(s)
  if (m) return `n:${normSecId(m[1])}`
  m = /^([一二三四五六七八九十]{1,3})[、.]/.exec(s)
  if (m) return `n:${normOrd(m[1])}`

  // Bullet -, •, ▪, −
  if (/^(?:[-–—−•·▪])\s*\S/.test(rawTrim)) return 'b:*'
  // Quoted legal definition “xxx”指 / "xxx" means
  if (/^[“"«][^”"»]{1,55}[”"»]\s*(?:，|,)?\s*(?:就|在)?[^。；;\n]{0,30}(?:指|是指|包括|具有|means\b|includes\b|has the meaning\b|désigne\b|s'entend\b)/i.test(rawTrim)) {
    return 'def:*'
  }
  return null
}

function isResetKey(k: string | null): boolean {
  if (!k) return false
  return k === 'sub:1' || k.startsWith('secsub:') || k.startsWith('art:') || k.startsWith('chap:')
}

function normalizeMatchKey(raw: string | null): string | null {
  if (!raw) return null
  if (raw.startsWith('secsub:')) {
    const [, , rest] = /^secsub:([^:]+):(.+)$/.exec(raw) || []
    return rest || 'sub:1'
  }
  return raw
}

function extractRawSecId(raw: string | null): string | null {
  if (!raw || !raw.startsWith('secsub:')) return null
  const m = /^secsub:([^:]+):/.exec(raw)
  return m ? m[1] : null
}

function scopedAnchorKeys(
  lines: string[],
  sharedSecs: Set<string>,
): { matchKeys: (string | null)[]; leafKeys: (string | null)[]; resets: boolean[] } {
  let secScope = ''
  let subScope = ''
  const useSecScope = sharedSecs.size >= 2
  const matchKeys: (string | null)[] = []
  const leafKeys: (string | null)[] = []
  const resets: boolean[] = []
  lines.forEach((ln, idx) => {
    const raw = anchorKey(ln)
    resets.push(idx > 0 && isResetKey(raw))
    const rawSec = extractRawSecId(raw)
    if (rawSec) {
      secScope = useSecScope && sharedSecs.has(rawSec) ? `sec:${rawSec}` : ''
    } else if (isResetKey(raw)) {
      secScope = ''
    }
    const mk = normalizeMatchKey(raw)
    leafKeys.push(mk)
    if (!mk) {
      matchKeys.push(null)
      return
    }
    if (mk.startsWith('art:') || mk.startsWith('chap:')) {
      subScope = ''
      matchKeys.push(mk)
      return
    }
    if (mk.startsWith('sub:')) {
      subScope = secScope ? `${secScope}:${mk}` : mk
      matchKeys.push(subScope)
      return
    }
    if (mk.startsWith('alpha:') || mk.startsWith('orditem:') || mk.startsWith('n:') || mk.startsWith('pnum:')) {
      const pfx = subScope || secScope
      matchKeys.push(pfx ? `${pfx}:${mk}` : mk)
      return
    }
    matchKeys.push(mk)
  })
  return { matchKeys, leafKeys, resets }
}

function isAnchorableKey(k: string | null): boolean {
  return Boolean(k && k !== 'b:*' && k !== 'def:*')
}

function parseLeafKindId(leaf: string): [string, string] {
  const idx = leaf.indexOf(':')
  return idx >= 0 ? [leaf.slice(0, idx), leaf.slice(idx + 1)] : [leaf, '']
}

function exactTierWeight(leaf: string): number {
  if (leaf.startsWith('chap:') || leaf.startsWith('art:') || leaf.startsWith('sec:') || leaf.startsWith('annex:')) {
    return 14
  }
  if (leaf.startsWith('sub:')) return 11
  if (leaf.startsWith('alpha:') || leaf.startsWith('orditem:')) return 9
  return 8
}

/**
 * 单调加权动态规划（最长公共锚点子序列）：
 * 彻底替代脆弱的贪心 relDiff <= 0.18 截断——即使一侧开头多出封面/标题/换行导致整体相对位移超过 20%，
 * 也能全局最优锁定两侧单调同号款项（art / sub / alpha / n），并严格遵守嵌套作用域与重置边界。
 */
function findOptimalAnchors(
  keysA: (string | null)[],
  leafA: (string | null)[],
  keysB: (string | null)[],
  leafB: (string | null)[],
  lenA: number,
  lenB: number,
): [number, number][] {
  const posA: number[] = []
  const posB: number[] = []
  for (let i = 0; i < lenA; i++) if (isAnchorableKey(keysA[i])) posA.push(i)
  for (let j = 0; j < lenB; j++) if (isAnchorableKey(keysB[j])) posB.push(j)

  const n = posA.length
  const m = posB.length
  if (n === 0 || m === 0) return []

  // 判断两侧是否属于“跨样式同号编号”（如波兰 1)/2) 对应中文 （1）/（2），或阿文 أ- 对应 1.）：
  // 仅当某侧不存在另一套数字编号层级时才启用 sub<->n 跨样式兼容，杜绝 (5) 与其下 1./2./3. 误配！
  const aHasSub = posA.some((i) => leafA[i]?.startsWith('sub:'))
  const aHasNum = posA.some((i) => leafA[i]?.startsWith('n:'))
  const bHasSub = posB.some((j) => leafB[j]?.startsWith('sub:'))
  const bHasNum = posB.some((j) => leafB[j]?.startsWith('n:'))
  const allowSubNumCross = (aHasSub && !aHasNum && bHasNum && !bHasSub) || (aHasNum && !aHasSub && bHasSub && !bHasNum)

  const scorePair = (ai: number, bi: number): number => {
    const ka = keysA[ai]!
    const kb = keysB[bi]!
    const la = leafA[ai]!
    const lb = leafB[bi]!
    const drift = Math.abs(ai / Math.max(1, lenA) - bi / Math.max(1, lenB))

    // 1. 作用域与叶锚点完全一致：最高权重
    if (ka === kb) {
      return exactTierWeight(la) - 1.5 * drift
    }
    const [kindA, idA] = parseLeafKindId(la)
    const [kindB, idB] = parseLeafKindId(lb)
    if (!idA || !idB) return 0

    // 跨字符体系同位锚点兼容（绝不打破 (1) sub:1 与 (i) alpha:i 的严格隔离！）：
    // - 罗马字目 (i)/(ii)/(iii) <-> 中文 （一）/（二）/（三） (orditem:1/2/3)
    // - 韩文 가./나./다. (orditem:1/2/3) <-> 译文 a./b./c. (alpha:a/b/c)
    // - 孟加拉语音译 (চ)/(ছ)/(জ) <-> (c)/(ch)/(j)
    if (idA !== idB) {
      if (drift > 0.4) return 0
      const romanOrdCompat =
        (kindA === 'alpha' && kindB === 'orditem' && ROMAN_TO_ORD[idA] === idB) ||
        (kindA === 'orditem' && kindB === 'alpha' && ROMAN_TO_ORD[idB] === idA)
      const alphaOrdCompat =
        (kindA === 'orditem' && kindB === 'alpha' && ALPHA_TO_ORD[idB] === idA) ||
        (kindA === 'alpha' && kindB === 'orditem' && ALPHA_TO_ORD[idA] === idB)
      const bnPhoneticCompat =
        kindA === 'alpha' && kindB === 'alpha' && BN_PHONETIC_PAIRS.has(`${idA}:${idB}`)
      if (romanOrdCompat || alphaOrdCompat || bnPhoneticCompat) {
        return 6.0 - 1.5 * drift
      }
      return 0
    }

    // 2. 同种叶锚点、仅外层作用域存在局部未识别差异（如一侧条头粘连导致未建 sec/sub 作用域）：降权匹配
    if (kindA === kindB) {
      // 严禁在多条法规中把距离过远的同名低阶子项强行跨条配对
      if (drift > 0.45 && (kindA === 'alpha' || kindA === 'n' || kindA === 'orditem')) return 0
      return Math.max(3.5, exactTierWeight(la) * 0.55 - 2.0 * drift)
    }

    // 3. 跨样式同号兼容：
    //    - pnum (波兰/俄语 1)/2)) <-> sub (中文 （1）/（2）) 或 n (1./2.)
    //    - sub <-> n（仅单层数字体系时）
    //    - orditem <-> n/sub
    //    - art <-> n（如英文 “3. In this Part” <-> 中文 “第3条 在本部分中”）
    const pnumCompat =
      (kindA === 'pnum' && (kindB === 'sub' || kindB === 'n')) ||
      ((kindA === 'sub' || kindA === 'n') && kindB === 'pnum')
    const subNumCompat =
      allowSubNumCross && ((kindA === 'sub' && kindB === 'n') || (kindA === 'n' && kindB === 'sub'))
    const ordCompat =
      (kindA === 'orditem' && (kindB === 'n' || kindB === 'sub')) ||
      ((kindA === 'n' || kindA === 'sub') && kindB === 'orditem')
    const artNumCompat =
      (kindA === 'art' && kindB === 'n') || (kindA === 'n' && kindB === 'art')
    if (pnumCompat || subNumCompat || ordCompat || artNumCompat) {
      if (drift > 0.45) return 0
      return (artNumCompat ? 5.5 : 6.5) - 1.5 * drift
    }
    return 0
  }

  // 标准 O(n*m) 单调 DP；极端超长法规（n*m > 400_000）使用宽带裁剪保性能
  const useBand = n * m > 400_000
  const stride = m + 1
  const dp = new Float64Array((n + 1) * stride)
  const back = new Uint8Array((n + 1) * stride) // 1=up(skip A), 2=left(skip B), 3=diag(match)

  for (let i = 1; i <= n; i++) {
    const ai = posA[i - 1]
    const rowOff = i * stride
    const prevOff = (i - 1) * stride
    const jMin = useBand ? Math.max(1, Math.floor((i / n - 0.35) * m)) : 1
    const jMax = useBand ? Math.min(m, Math.ceil((i / n + 0.35) * m)) : m

    if (useBand && jMin > 1) {
      for (let j = 1; j < jMin; j++) {
        dp[rowOff + j] = dp[prevOff + j]
        back[rowOff + j] = 1
      }
    }

    for (let j = jMin; j <= jMax; j++) {
      let best = dp[prevOff + j]
      let dir = 1
      const left = dp[rowOff + j - 1]
      if (left > best) {
        best = left
        dir = 2
      }
      const w = scorePair(ai, posB[j - 1])
      if (w > 0) {
        const diag = dp[prevOff + j - 1] + w
        if (diag > best) {
          best = diag
          dir = 3
        }
      }
      dp[rowOff + j] = best
      back[rowOff + j] = dir
    }

    if (useBand && jMax < m) {
      for (let j = jMax + 1; j <= m; j++) {
        const up = dp[prevOff + j]
        const left = dp[rowOff + j - 1]
        if (left > up) {
          dp[rowOff + j] = left
          back[rowOff + j] = 2
        } else {
          dp[rowOff + j] = up
          back[rowOff + j] = 1
        }
      }
    }
  }

  const anchors: [number, number][] = []
  let i = n
  let j = m
  while (i > 0 && j > 0) {
    const dir = back[i * stride + j]
    if (dir === 3) {
      anchors.push([posA[i - 1], posB[j - 1]])
      i -= 1
      j -= 1
    } else if (dir === 2) {
      j -= 1
    } else {
      i -= 1
    }
  }
  anchors.reverse()
  return anchors
}

/** 单调不跳桶分组：保证 1 <= k <= list.length 时返回的 k 个组每一组都非空，绝不产生空串或邻行错位 */
export function groupMonotone(list: string[], k: number): string[] {
  if (list.length === 0) return []
  if (k <= 1) return [list.join('\n')]
  if (list.length <= k) return [...list]
  const total = list.reduce((n, x) => n + x.length, 0) || 1
  const out: string[][] = Array.from({ length: k }, () => [])
  let acc = 0
  let g = 0
  for (let i = 0; i < list.length; i++) {
    const x = list[i]
    const remaining = list.length - i
    const bucketsAfter = k - 1 - g
    if (out[g].length > 0) {
      if (remaining <= bucketsAfter) {
        g += 1
      } else {
        const boundary = ((g + 1) / k) * total
        if (acc + x.length * 0.45 >= boundary && g < k - 1) {
          g += 1
        }
      }
    }
    out[g].push(x)
    acc += x.length
  }
  return out.map((o) => o.join('\n'))
}

function alignSpan(subA: string[], subB: string[]): [string, string][] {
  if (!subA.length && !subB.length) return []
  if (subA.length === subB.length) return subA.map((x, i) => [x, subB[i]])
  const k = Math.min(subA.length, subB.length, 96)
  if (k <= 1) return [[subA.join('\n'), subB.join('\n')]]
  const ga = groupMonotone(subA, k)
  const gb = groupMonotone(subB, k)
  return ga.map((x, i) => [x, gb[i]])
}

/** 原文与中文译文逐段结构对齐：保证只要双方均非空，绝不出现空行（“暂无中文对照”）或款项错行 */
export function alignBilingualParagraphs(
  origBody: string,
  zhBody: string,
  strippedHeading = '',
): [string, string][] {
  const cleanOrig = (origBody || '').trim()
  const cleanZh = (zhBody || '').trim()
  if (!cleanOrig || !cleanZh) return [[origBody || '', zhBody || '']]

  const a = parasFromReflow(cleanOrig)
  let b = parasFromReflow(cleanZh)
  if (!a.length || !b.length) return [[cleanOrig, cleanZh]]

  // 若原文已剥离条标题，而译文首行仍保留了独立短标题行：
  // 仅当译文第二行本身不带显式锚点时直接并入；若第二行带显式锚点则交由下方 DP 锚点自然归并到首行上方，不破坏第二行锚点！
  const b0IsBareTitle =
    Boolean(strippedHeading) &&
    b.length >= 2 &&
    b[0].length <= 55 &&
    !/[。；！？.;!?]$/.test(b[0]) &&
    !anchorKey(b[0])
  const a0IsBody = Boolean(anchorKey(a[0])) || a[0].length >= 55 || /[.;:!?—]$/.test(a[0])
  if (b0IsBareTitle && a0IsBody && !anchorKey(b[1])) {
    b = [`${b[0]} ${b[1]}`, ...b.slice(2)]
  }

  // 即使 a.length === b.length，也必须先跑显式款项/章节/条号锚点对齐，防止前部多拆一行、尾部少拆一行时被盲目下标配对冲掉锚点
  const secCountA = new Map<string, number>()
  const secCountB = new Map<string, number>()
  for (const ln of a) {
    const sc = extractRawSecId(anchorKey(ln))
    if (sc) secCountA.set(sc, (secCountA.get(sc) || 0) + 1)
  }
  for (const ln of b) {
    const sc = extractRawSecId(anchorKey(ln))
    if (sc) secCountB.set(sc, (secCountB.get(sc) || 0) + 1)
  }
  const sharedSecs = new Set(
    [...secCountA.keys()].filter((sc) => secCountA.get(sc) === 1 && secCountB.get(sc) === 1),
  )

  const { matchKeys: keysA, leafKeys: leafA } = scopedAnchorKeys(a, sharedSecs)
  const { matchKeys: keysB, leafKeys: leafB } = scopedAnchorKeys(b, sharedSecs)

  const anchors = findOptimalAnchors(keysA, leafA, keysB, leafB, a.length, b.length)

  if (!anchors.length) {
    // 若无显式锚点但译文首行仍是剥离后的孤立短标题，合并后再做单调对齐防首行错位
    if (b0IsBareTitle && a0IsBody) {
      b = [`${b[0]} ${b[1]}`, ...b.slice(2)]
    }
    return alignSpan(a, b)
  }

  // 若第一个锚点在 (0, 0) 之后，且译文第 0 行是未剥离的短标题而原文第 0 行已是正文，避免首段误配
  if (b0IsBareTitle && a0IsBody && anchors[0][0] === 0 && anchors[0][1] === 1) {
    // stops 循环会自动把 b[0] 拼到 b[1] 顶部，完美对齐
  } else if (b0IsBareTitle && a0IsBody && anchors[0][0] > 0 && anchors[0][1] > 1) {
    b = [`${b[0]}\n${b[1]}`, ...b.slice(2)]
    for (let k = 0; k < anchors.length; k++) {
      anchors[k] = [anchors[k][0], anchors[k][1] - 1]
    }
  }

  const pairs: [string, string][] = []
  let prevA = 0
  let prevB = 0
  const stops: [number, number][] = [...anchors, [a.length, b.length]]
  for (const [endA, endB] of stops) {
    const segA = a.slice(prevA, endA)
    const segB = b.slice(prevB, endB)
    if (segA.length > 0 && segB.length > 0) {
      pairs.push(...alignSpan(segA, segB))
    } else if (segA.length > 0) {
      if (pairs.length > 0) {
        pairs[pairs.length - 1][0] += '\n' + segA.join('\n')
      } else if (endA < a.length) {
        a[endA] = segA.join('\n') + '\n' + a[endA]
      }
    } else if (segB.length > 0) {
      if (pairs.length > 0) {
        pairs[pairs.length - 1][1] += '\n' + segB.join('\n')
      } else if (endB < b.length) {
        b[endB] = segB.join('\n') + '\n' + b[endB]
      }
    }
    prevA = endA
    prevB = endB
  }
  return pairs.length ? pairs : [[cleanOrig, cleanZh]]
}
