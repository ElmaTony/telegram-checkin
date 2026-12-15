// ==========================================================================
// 轻量零外链纯前端 SVG 二维码生成器（Byte Mode, ECC Level M, Version 1–15）
// ==========================================================================

const ALIGN_COORDS = {
 1: [],
 2: [6, 18],
 3: [6, 22],
 4: [6, 26],
 5: [6, 30],
 6: [6, 34],
 7: [6, 22, 38],
 8: [6, 24, 42],
 9: [6, 26, 46],
 10: [6, 28, 50],
 11: [6, 30, 54],
 12: [6, 32, 58],
 13: [6, 34, 62],
 14: [6, 26, 46, 66],
 15: [6, 26, 48, 70],
};

// [version, capacityBytes, ecPerBlock, [[groupCount, groupDataCw], ...]]
const VERSION_M_SPECS = [
 [1, 14, 10, [[1, 16]]],
 [2, 26, 16, [[1, 28]]],
 [3, 42, 26, [[1, 44]]],
 [4, 62, 18, [[2, 32]]],
 [5, 84, 24, [[2, 43]]],
 [6, 106, 16, [[4, 27]]],
 [7, 122, 18, [[4, 31]]],
 [8, 152, 22, [[2, 38], [2, 39]]],
 [9, 180, 22, [[3, 36], [2, 37]]],
 [10, 213, 26, [[4, 43], [1, 44]]],
 [11, 251, 20, [[1, 50], [4, 51]]],
 [12, 287, 22, [[6, 36], [2, 37]]],
 [13, 331, 22, [[8, 37], [1, 38]]],
 [14, 362, 24, [[4, 40], [5, 41]]],
 [15, 412, 24, [[5, 41], [5, 42]]],
];

const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);
(function initGfTables(){
 let x = 1;
 for (let i = 0; i < 255; i++){
  GF_EXP[i] = x;
  GF_EXP[i + 255] = x;
  GF_LOG[x] = i;
  x <<= 1;
  if (x & 0x100) x ^= 0x11d;
 }
})();

function gfMul(a, b){
 if (a === 0 || b === 0) return 0;
 return GF_EXP[GF_LOG[a] + GF_LOG[b]];
}

function rsGeneratorPoly(ecLen){
 let poly = [1];
 for (let i = 0; i < ecLen; i++){
  const next = new Array(poly.length + 1).fill(0);
  const factor = GF_EXP[i];
  for (let j = 0; j < poly.length; j++){
   next[j] ^= poly[j];
   next[j + 1] ^= gfMul(poly[j], factor);
  }
  poly = next;
 }
 return poly;
}

function rsComputeEc(data, ecLen){
 const gen = rsGeneratorPoly(ecLen);
 const res = new Uint8Array(data.length + ecLen);
 res.set(data, 0);
 for (let i = 0; i < data.length; i++){
  const coef = res[i];
  if (coef !== 0){
   for (let j = 0; j < gen.length; j++){
    res[i + j] ^= gfMul(gen[j], coef);
   }
  }
 }
 return res.slice(data.length);
}

function bchFormatInfo(maskId){
 // ECC M = 00
 const data = (0b00 << 3) | (maskId & 7);
 let d = data << 10;
 const poly = 0x537;
 for (let i = 14; i >= 10; i--){
  if ((d >> i) & 1) d ^= (poly << (i - 10));
 }
 return ((data << 10) | d) ^ 0x5412;
}

function bchVersionInfo(version){
 let d = version << 12;
 const poly = 0x1f25;
 for (let i = 17; i >= 12; i--){
  if ((d >> i) & 1) d ^= (poly << (i - 12));
 }
 return (version << 12) | d;
}

function encodeBytes(text){
 if (typeof TextEncoder !== 'undefined'){
  return new TextEncoder().encode(String(text || ''));
 }
 const s = unescape(encodeURIComponent(String(text || '')));
 const out = new Uint8Array(s.length);
 for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
 return out;
}

function buildCodewords(bytes, spec){
 const [ver, , ecPerBlock, groups] = spec;
 const totalDataCw = groups.reduce((acc, [cnt, dcw]) => acc + cnt * dcw, 0);
 const bits = [];
 const pushBits = (val, len) => {
  for (let i = len - 1; i >= 0; i--) bits.push((val >> i) & 1);
 };
 pushBits(0b0100, 4); // Byte mode
 pushBits(bytes.length, ver >= 10 ? 16 : 8);
 for (const b of bytes) pushBits(b, 8);
 const maxBits = totalDataCw * 8;
 const term = Math.min(4, maxBits - bits.length);
 for (let i = 0; i < term; i++) bits.push(0);
 while (bits.length % 8 !== 0) bits.push(0);
 const pads = [0xec, 0x11];
 let pIdx = 0;
 while (bits.length < maxBits){
  pushBits(pads[pIdx & 1], 8);
  pIdx++;
 }
 const dataCw = new Uint8Array(totalDataCw);
 for (let i = 0; i < totalDataCw; i++){
  let v = 0;
  for (let b = 0; b < 8; b++) v = (v << 1) | bits[i * 8 + b];
  dataCw[i] = v;
 }
 const dataBlocks = [];
 const ecBlocks = [];
 let offset = 0;
 for (const [cnt, dcw] of groups){
  for (let k = 0; k < cnt; k++){
   const blk = dataCw.slice(offset, offset + dcw);
   offset += dcw;
   dataBlocks.push(blk);
   ecBlocks.push(rsComputeEc(blk, ecPerBlock));
  }
 }
 const interleaved = [];
 const maxDcw = Math.max(...dataBlocks.map(b => b.length));
 for (let i = 0; i < maxDcw; i++){
  for (const b of dataBlocks) if (i < b.length) interleaved.push(b[i]);
 }
 for (let i = 0; i < ecPerBlock; i++){
  for (const e of ecBlocks) if (i < e.length) interleaved.push(e[i]);
 }
 return interleaved;
}

function buildMatrixBase(version){
 const size = 17 + 4 * version;
 const modules = Array.from({length: size}, () => new Int8Array(size)); // 0/1
 const isFunc = Array.from({length: size}, () => new Uint8Array(size));

 const setFunc = (r, c, v) => {
  if (r < 0 || r >= size || c < 0 || c >= size) return;
  modules[r][c] = v ? 1 : 0;
  isFunc[r][c] = 1;
 };
 const drawFinder = (r0, c0) => {
  for (let dr = -1; dr <= 7; dr++){
   for (let dc = -1; dc <= 7; dc++){
    const r = r0 + dr, c = c0 + dc;
    if (r < 0 || r >= size || c < 0 || c >= size) continue;
    const inBox = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
    const on = inBox && (dr === 0 || dr === 6 || dc === 0 || dc === 6 || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4));
    setFunc(r, c, on ? 1 : 0);
   }
  }
 };
 drawFinder(0, 0);
 drawFinder(0, size - 7);
 drawFinder(size - 7, 0);

 for (let i = 8; i < size - 8; i++){
  const v = (i % 2 === 0) ? 1 : 0;
  if (!isFunc[6][i]) setFunc(6, i, v);
  if (!isFunc[i][6]) setFunc(i, 6, v);
 }

 const coords = ALIGN_COORDS[version] || [];
 for (const ar of coords){
  for (const ac of coords){
   if ((ar === 6 && ac === 6) || (ar === 6 && ac === size - 7) || (ar === size - 7 && ac === 6)) continue;
   for (let dr = -2; dr <= 2; dr++){
    for (let dc = -2; dc <= 2; dc++){
     const on = Math.max(Math.abs(dr), Math.abs(dc)) !== 1;
     setFunc(ar + dr, ac + dc, on ? 1 : 0);
    }
   }
  }
 }

 setFunc(4 * version + 9, 8, 1);

 // Reserve format info
 for (let i = 0; i <= 8; i++){
  if (i !== 6){
   isFunc[8][i] = 1;
   isFunc[i][8] = 1;
  }
 }
 for (let i = 0; i < 8; i++) isFunc[8][size - 1 - i] = 1;
 for (let i = 0; i < 7; i++) isFunc[size - 1 - i][8] = 1;

 // Version info
 if (version >= 7){
  const vbits = bchVersionInfo(version);
  for (let i = 0; i < 18; i++){
   const bit = (vbits >> i) & 1;
   const a = Math.floor(i / 3), b = (i % 3) + size - 11;
   setFunc(a, b, bit);
   setFunc(b, a, bit);
  }
 }
 return {size, modules, isFunc};
}

function maskCond(maskId, r, c){
 switch (maskId){
  case 0: return (r + c) % 2 === 0;
  case 1: return r % 2 === 0;
  case 2: return c % 3 === 0;
  case 3: return (r + c) % 3 === 0;
  case 4: return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
  case 5: return ((r * c) % 2 + (r * c) % 3) === 0;
  case 6: return (((r * c) % 2 + (r * c) % 3) % 2) === 0;
  case 7: return (((r + c) % 2 + (r * c) % 3) % 2) === 0;
  default: return false;
 }
}

function applyDataAndMask(base, codewords, maskId){
 const size = base.size;
 const grid = base.modules.map(row => new Int8Array(row));
 const isFunc = base.isFunc;

 let cwIdx = 0, bitIdx = 7;
 let up = true;
 for (let right = size - 1; right >= 1; right -= 2){
  if (right === 6) right = 5;
  for (let vert = 0; vert < size; vert++){
   const r = up ? (size - 1 - vert) : vert;
   for (let j = 0; j < 2; j++){
    const c = right - j;
    if (isFunc[r][c]) continue;
    let bit = 0;
    if (cwIdx < codewords.length){
     bit = (codewords[cwIdx] >> bitIdx) & 1;
     if (--bitIdx < 0){ bitIdx = 7; cwIdx++; }
    }
    grid[r][c] = bit ^ (maskCond(maskId, r, c) ? 1 : 0);
   }
  }
  up = !up;
 }

 const fmt = bchFormatInfo(maskId);
 for (let i = 0; i < 6; i++) grid[8][i] = (fmt >> (14 - i)) & 1;
 grid[8][7] = (fmt >> 8) & 1;
 grid[8][8] = (fmt >> 7) & 1;
 grid[7][8] = (fmt >> 6) & 1;
 for (let i = 0; i < 6; i++) grid[5 - i][8] = (fmt >> (5 - i)) & 1;

 for (let i = 0; i < 7; i++) grid[size - 1 - i][8] = (fmt >> (14 - i)) & 1;
 for (let i = 0; i < 8; i++) grid[8][size - 8 + i] = (fmt >> (7 - i)) & 1;
 return grid;
}

function penaltyScore(grid){
 const n = grid.length;
 let score = 0;
 const evalLine = getVal => {
  let runColor = getVal(0), runLen = 1;
  for (let i = 1; i < n; i++){
   const v = getVal(i);
   if (v === runColor){
    runLen++;
   }else{
    if (runLen >= 5) score += 3 + (runLen - 5);
    runColor = v;
    runLen = 1;
   }
  }
  if (runLen >= 5) score += 3 + (runLen - 5);
 };
 for (let r = 0; r < n; r++){
  evalLine(c => grid[r][c]);
  evalLine(r2 => grid[r2][r]);
 }
 for (let r = 0; r < n - 1; r++){
  for (let c = 0; c < n - 1; c++){
   const v = grid[r][c];
   if (v === grid[r][c + 1] && v === grid[r + 1][c] && v === grid[r + 1][c + 1]) score += 3;
  }
 }
 let dark = 0;
 for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (grid[r][c]) dark++;
 const pct = Math.abs((dark * 100) / (n * n) - 50);
 score += Math.floor(pct / 5) * 10;
 return score;
}

export function encodeQrMatrix(text){
 const bytes = encodeBytes(text);
 const spec = VERSION_M_SPECS.find(([, cap]) => bytes.length <= cap);
 if (!spec) return null;
 const cw = buildCodewords(bytes, spec);
 const base = buildMatrixBase(spec[0]);
 let bestGrid = null, bestScore = Infinity;
 for (let mask = 0; mask < 8; mask++){
  const g = applyDataAndMask(base, cw, mask);
  const s = penaltyScore(g);
  if (s < bestScore){
   bestScore = s;
   bestGrid = g;
  }
 }
 return bestGrid;
}

function escapeXmlAttr(v){
 return String(v ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
}

export function qrSvgMarkup(text, {margin = 4, fg = '#111318', bg = '#ffffff', label = '扫码打开手机控制端'} = {}){
 const grid = encodeQrMatrix(text);
 if (!grid) return '<div class="qr-placeholder">链接过长，请直接使用下方复制链接功能在手机浏览器打开。</div>';
 const n = grid.length;
 const total = n + margin * 2;
 let d = '';
 for (let r = 0; r < n; r++){
  let c = 0;
  while (c < n){
   if (!grid[r][c]){ c++; continue; }
   const start = c;
   while (c < n && grid[r][c]) c++;
   d += `M${start + margin},${r + margin}h${c - start}v1h-${c - start}z`;
  }
 }
 return `<svg viewBox="0 0 ${total} ${total}" role="img" aria-label="${escapeXmlAttr(label)}" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg"><rect width="${total}" height="${total}" fill="${escapeXmlAttr(bg)}"/><path d="${d}" fill="${escapeXmlAttr(fg)}"/></svg>`;
}
