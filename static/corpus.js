// Coherent corpus generator (strictly no built-in text sentences in public source;
// supports optional local categorized blocks loaded from data/local-corpus.json or external pools)
// plus smart coherent text splitting for splitting long prose into sequential chat lines.

// Category metadata for UI dropdown selection when optional local corpus blocks are loaded.
export const MESSAGER_CORPUS_CATEGORIES = [
 { id: 'all', label: '全部分类' },
 { id: 'cold_joke', label: '冷笑话' },
 { id: 'soup', label: '心灵鸡汤' },
 { id: 'skit', label: '段子' },
 { id: 'meme', label: '中文社区网络梗' },
];

export function resolveCorpusCategories(localCorpus = null) {
 const rawCats = localCorpus && typeof localCorpus === 'object' ? localCorpus.categories : null;
 if (!rawCats || typeof rawCats !== 'object') return MESSAGER_CORPUS_CATEGORIES;
 const availableKeys = Object.keys(rawCats).filter(k => Array.isArray(rawCats[k]) && rawCats[k].length > 0);
 if (!availableKeys.length) return MESSAGER_CORPUS_CATEGORIES;
 const knownMap = new Map(MESSAGER_CORPUS_CATEGORIES.filter(c => c.id !== 'all').map(c => [c.id, c.label]));
 const ordered = [{ id: 'all', label: '全部分类' }];
 const seen = new Set(['all']);
 for (const item of MESSAGER_CORPUS_CATEGORIES) {
  if (item.id !== 'all' && availableKeys.includes(item.id)) {
   ordered.push(item);
   seen.add(item.id);
  }
 }
 for (const key of availableKeys) {
  if (!seen.has(key)) {
   ordered.push({ id: key, label: knownMap.get(key) || key });
   seen.add(key);
  }
 }
 return ordered;
}

export const MESSAGER_CATEGORIZED_BLOCKS = Object.freeze({});
export const MESSAGER_STORY_BLOCKS = Object.freeze([]);
export const MESSAGER_CORPUS_POOL = Object.freeze([]);

function fnv1a32Base36(str) {
 let h = 0x811c9dc5;
 for (let i = 0; i < str.length; i++) {
  h ^= str.charCodeAt(i);
  h = Math.imul(h, 0x01000193) >>> 0;
 }
 return h.toString(36);
}

function isPlaceholderOnlyCorpus(text) {
 const lines = String(text || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
 if (!lines.length) return true;
 return lines.every(line => !/[\u4e00-\u9fff]/.test(line) && (/^([0-9a-zA-Z])\1{2,}$/.test(line) || line.length <= 2));
}

export function isLegacySeedCorpus(input, legacyHashes = null) {
 if (!legacyHashes || (typeof legacyHashes.has !== 'function' && !Array.isArray(legacyHashes))) {
  return false;
 }
 const hashSet = legacyHashes instanceof Set ? legacyHashes : new Set(legacyHashes);
 if (!hashSet.size) return false;
 const lines = Array.isArray(input)
  ? input.map(s => String(s || '').trim()).filter(Boolean)
  : String(input || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
 if (!lines.length) return false;
 let hits = 0;
 for (const line of lines) {
  const nk = normCorpusKey(line);
  if (nk && hashSet.has(fnv1a32Base36(nk))) hits += 1;
 }
 return hits > 0 && (lines.length < 10 ? hits === lines.length : hits / lines.length >= 0.6);
}

function hanCount(str) {
 const matches = String(str || '').match(/[\u4e00-\u9fff]/g);
 return matches ? matches.length : 0;
}

function shuffleArray(list) {
 const arr = [...list];
 for (let i = arr.length - 1; i > 0; i--) {
  const j = Math.floor(Math.random() * (i + 1));
  [arr[i], arr[j]] = [arr[j], arr[i]];
 }
 return arr;
}

function normCorpusKey(str) {
 return String(str || '').replace(/[\s，,。.！!？?；;：:、'"“”‘’()（）]/g, '').toLowerCase();
}

function normalizeCategoryBlocks(rawBlocks) {
 if (!rawBlocks || typeof rawBlocks !== 'object') return {};
 const clean = {};
 for (const [key, val] of Object.entries(rawBlocks)) {
  if (!Array.isArray(val)) continue;
  const blocks = [];
  for (const item of val) {
   if (Array.isArray(item)) {
    const lines = item.map(s => String(s || '').trim()).filter(Boolean);
    if (lines.length) blocks.push(lines);
   } else if (typeof item === 'string' && item.trim()) {
    blocks.push([item.trim()]);
   }
  }
  if (!blocks.length) continue;
  clean[String(key).trim().toLowerCase()] = blocks;
 }
 return clean;
}

function buildInterleavedBlocks(catId, categorizedBlocks) {
 const keys = Object.keys(categorizedBlocks);
 if (!keys.length) return [];
 if (catId !== 'all' && Array.isArray(categorizedBlocks[catId])) {
  const primary = shuffleArray(categorizedBlocks[catId].map(b => [...b]));
  const fallback = [];
  for (const key of keys) {
   if (key !== catId) fallback.push(...categorizedBlocks[key].map(b => [...b]));
  }
  return [...primary, ...shuffleArray(fallback)];
 }
 const buckets = keys.map(k => shuffleArray(categorizedBlocks[k].map(b => [...b])));
 const interleaved = [];
 let idx = 0;
 let pushed = true;
 while (pushed) {
  pushed = false;
  for (const bucket of buckets) {
   if (idx < bucket.length) {
    interleaved.push(bucket[idx]);
    pushed = true;
   }
  }
  idx += 1;
 }
 return interleaved;
}

export function generateMessagerCorpus(existingText = '', targetCount = 60, poolOrOptions = MESSAGER_CORPUS_POOL, maybeOptions = {}) {
 let pool = [];
 let opts = maybeOptions || {};
 if (Array.isArray(poolOrOptions)) {
  pool = poolOrOptions;
 } else if (poolOrOptions && typeof poolOrOptions === 'object') {
  opts = poolOrOptions;
  if (Array.isArray(opts.pool)) pool = opts.pool;
 }
 const categorizedBlocks = normalizeCategoryBlocks(opts.categorizedBlocks);
 const category = String(opts.category || 'all').trim().toLowerCase();
 const replaceExisting = Boolean(opts.replaceExisting);
 const maxPool = Math.max(30, Math.min(50000, Number(opts.maxPool) || 50000));
 const want = Math.max(30, Math.min(maxPool, Number(targetCount) || 60));
 const rawLines = String(existingText || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
 const isPlaceholder = isPlaceholderOnlyCorpus(existingText);
 const replacedLegacy = !replaceExisting && !isPlaceholder && rawLines.length > 0 && isLegacySeedCorpus(rawLines, opts.legacyHashes);
 const existingLines = (isPlaceholder || replacedLegacy) ? [] : rawLines;
 const hasSource = Object.keys(categorizedBlocks).length > 0 || pool.length > 0;
 const targetBlocks = (category !== 'all' && Array.isArray(categorizedBlocks[category]))
  ? categorizedBlocks[category]
  : Object.values(categorizedBlocks).flat();
 const hasMultiLineBlocks = targetBlocks.some(b => Array.isArray(b) && b.length > 1);
 if (!hasSource) {
  return {
   text: existingLines.join('\n'),
   count: existingLines.length,
   category,
   multiLineBlocks: false,
   replacedPlaceholder: !replaceExisting && isPlaceholder && Boolean(rawLines.length),
   replacedLegacy: false,
  };
 }

 const base = [];
 const seen = new Set();
 const seenNorm = new Set();
 for (const line of (replaceExisting ? [] : existingLines)) {
  const clean = String(line || '').trim();
  if (!clean) continue;
  const nk = normCorpusKey(clean);
  if (seen.has(clean) || (nk && seenNorm.has(nk))) continue;
  seen.add(clean);
  if (nk) seenNorm.add(nk);
  base.push(clean);
 }
 const avoidSet = new Set(replaceExisting ? existingLines : []);
 const avoidNorm = new Set(replaceExisting ? existingLines.map(normCorpusKey).filter(Boolean) : []);
 const out = [...base];

 const canUseLine = (line, allowAvoid = false) => {
  const clean = String(line || '').trim();
  if (!clean || seen.has(clean)) return false;
  const nk = normCorpusKey(clean);
  if (nk && seenNorm.has(nk)) return false;
  if (!allowAvoid && (avoidSet.has(clean) || (nk && avoidNorm.has(nk)))) return false;
  return true;
 };

 const pushUnique = (line, allowAvoid = false) => {
  const clean = String(line || '').trim();
  if (!canUseLine(clean, allowAvoid)) return false;
  const nk = normCorpusKey(clean);
  seen.add(clean);
  if (nk) seenNorm.add(nk);
  out.push(clean);
  return true;
 };

 if (Object.keys(categorizedBlocks).length > 0) {
  const blocks = buildInterleavedBlocks(category, categorizedBlocks);
  const usedBlockIndices = new Set();
  for (const allowAvoid of [false, true]) {
   for (let bi = 0; bi < blocks.length; bi++) {
    if (out.length >= want) break;
    if (usedBlockIndices.has(bi)) continue;
    const block = blocks[bi];
    if (block.length > 1 && !allowAvoid && block.some(line => !canUseLine(line, false))) {
     continue;
    }
    let addedHere = 0;
    for (const line of block) {
     if (out.length >= want) break;
     if (pushUnique(line, allowAvoid)) addedHere += 1;
    }
    if (addedHere > 0) usedBlockIndices.add(bi);
   }
  }
 }
 for (const allowAvoid of [false, true]) {
  if (out.length >= want) break;
  for (const item of shuffleArray(pool)) {
   if (out.length >= want) break;
   pushUnique(item, allowAvoid);
  }
 }
 return {
  text: out.join('\n'),
  count: out.length,
  category,
  multiLineBlocks: hasMultiLineBlocks,
  replacedPlaceholder: !replaceExisting && isPlaceholder && Boolean(rawLines.length),
  replacedLegacy,
 };
}

function splitLongClause(clause, idealMax, hardMax) {
 const clean = String(clause || '').trim();
 if (!clean) return [];
 if (clean.length <= idealMax) return [clean];
 // Split on comma/enumeration/colon boundaries without lookbehind (iOS 15–16.3 Safari safe).
 const subParts = (clean.match(/[^，,、：:]+[，,、：:]*|[，,、：:]+/g) || []).map(s => s.trim()).filter(Boolean);
 const grouped = [];
 let buf = '';
 for (const part of subParts) {
  if (!buf) {
   buf = part;
   continue;
  }
  if ((buf + part).length <= idealMax) {
   buf += part;
  } else {
   grouped.push(buf.replace(/[，,、：:]+$/, '').trim() || buf);
   buf = part;
  }
 }
 if (buf) {
  grouped.push(buf);
 }
 const finalParts = [];
 for (const item of grouped) {
  const codepoints = Array.from(item);
  if (codepoints.length <= hardMax) {
   finalParts.push(item);
  } else {
   for (let i = 0; i < codepoints.length; i += hardMax) {
    finalParts.push(codepoints.slice(i, i + hardMax).join('').trim());
   }
  }
 }
 return finalParts.filter(Boolean);
}

export function splitCoherentText(rawText, {minHan = 4, idealMax = 32, hardMax = 500, maxLines = 50000} = {}) {
 const raw = String(rawText || '').trim();
 if (!raw) {
  return {text: '', lines: [], count: 0, truncated: false};
 }
 const paragraphs = raw.split(/\r?\n+/).map(s => s.trim()).filter(Boolean);
 const rawClauses = [];
 for (const para of paragraphs) {
  const sentences = (para.match(/[^。！？!?；;…]+[。！？!?；;…]*|[。！？!?；;…]+/g) || []).map(s => s.trim()).filter(Boolean);
  for (const sent of sentences) {
   const trimmedEnd = sent.replace(/[。；;]+$/, '').trim();
   if (!trimmedEnd) continue;
   for (const piece of splitLongClause(trimmedEnd, idealMax, hardMax)) {
    const cleaned = piece.replace(/[，,、：:]+$/, '').trim() || piece;
    if (cleaned) rawClauses.push(cleaned);
   }
  }
 }
 // Merge tiny fragments (fewer than minHan Chinese chars and short overall) with adjacent clauses.
 const merged = [];
 let carry = '';
 for (let i = 0; i < rawClauses.length; i++) {
  let cur = carry ? (carry + (/^[？?！!。，,、]/.test(rawClauses[i]) ? '' : '，') + rawClauses[i]) : rawClauses[i];
  carry = '';
  const isTiny = hanCount(cur) < minHan && cur.length < 6 && !/[？?！!]$/.test(cur);
  if (isTiny && i + 1 < rawClauses.length && (cur.length + 1 + rawClauses[i + 1].length) <= hardMax) {
   carry = cur;
   continue;
  }
  if (isTiny && merged.length > 0 && (merged[merged.length - 1].length + 1 + cur.length) <= hardMax) {
   merged[merged.length - 1] = merged[merged.length - 1].replace(/[。；;，,]+$/, '') + '，' + cur;
   continue;
  }
  merged.push(cur);
 }
 if (carry) {
  if (merged.length > 0 && (merged[merged.length - 1].length + 1 + carry.length) <= hardMax) {
   merged[merged.length - 1] = merged[merged.length - 1].replace(/[。；;，,]+$/, '') + '，' + carry;
  } else {
   merged.push(carry);
  }
 }
 const truncated = merged.length > maxLines;
 const lines = merged.slice(0, maxLines);
 return {
  text: lines.join('\n'),
  lines,
  count: lines.length,
  truncated,
 };
}
