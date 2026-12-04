/* Xiaobai Family iOS OTA — Pure Local ISO/IEC 18004 QR Code Generator
 *
 * Zero external dependencies, 100% offline/self-hosted.
 * Supports QR Versions 1–20, Byte mode (UTF-8), ECC levels L/M/Q/H,
 * standard 8-mask penalty evaluation, SVG <path> output, and Canvas rendering.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.LocalQRCode = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const MIN_VERSION = 1;
  const MAX_VERSION = 20;

  // ISO/IEC 18004 Format info ECC indicator bits (2-bit values)
  const ECC_FORMAT_BITS = {
    L: 1, // 01
    M: 0, // 00
    Q: 3, // 11
    H: 2, // 10
  };

  // ISO/IEC 18004 Table 9: EC codewords per block for Versions 1..20
  const ECC_CODEWORDS_PER_BLOCK = {
    L: [0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28],
    M: [0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26],
    Q: [0, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30],
    H: [0, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28],
  };

  // ISO/IEC 18004 Table 9: Number of error-correction blocks for Versions 1..20
  const NUM_EC_BLOCKS = {
    L: [0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8],
    M: [0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16],
    Q: [0, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20],
    H: [0, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25],
  };

  function utf8Bytes(str) {
    if (typeof TextEncoder !== "undefined") {
      return Array.from(new TextEncoder().encode(str));
    }
    const bytes = [];
    for (let i = 0; i < str.length; i++) {
      let cp = str.codePointAt(i);
      if (cp > 0xffff) i++;
      if (cp < 0x80) {
        bytes.push(cp);
      } else if (cp < 0x800) {
        bytes.push(0xc0 | (cp >> 6), 0x80 | (cp & 0x3f));
      } else if (cp < 0x10000) {
        bytes.push(0xe0 | (cp >> 12), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
      } else {
        bytes.push(
          0xf0 | (cp >> 18),
          0x80 | ((cp >> 12) & 0x3f),
          0x80 | ((cp >> 6) & 0x3f),
          0x80 | (cp & 0x3f)
        );
      }
    }
    return bytes;
  }

  function getAlignmentPositions(version) {
    if (version === 1) return [];
    const numAlign = Math.floor(version / 7) + 2;
    const step = Math.ceil((version * 4 + 4) / (numAlign * 2 - 2)) * 2;
    const result = [6];
    for (let pos = version * 4 + 10; result.length < numAlign; pos -= step) {
      result.splice(1, 0, pos);
    }
    return result;
  }

  function getNumRawDataModules(version) {
    let result = (16 * version + 128) * version + 64;
    if (version >= 2) {
      const numAlign = Math.floor(version / 7) + 2;
      result -= (25 * numAlign - 10) * numAlign - 55;
      if (version >= 7) {
        result -= 36;
      }
    }
    return result;
  }

  function getNumDataCodewords(version, ecc) {
    const totalCW = Math.floor(getNumRawDataModules(version) / 8);
    return totalCW - ECC_CODEWORDS_PER_BLOCK[ecc][version] * NUM_EC_BLOCKS[ecc][version];
  }

  function byteCountBits(version) {
    return version <= 9 ? 8 : 16;
  }

  function chooseVersion(byteLen, ecc) {
    for (let v = MIN_VERSION; v <= MAX_VERSION; v++) {
      const dataBitsCap = getNumDataCodewords(v, ecc) * 8;
      const neededBits = 4 + byteCountBits(v) + byteLen * 8;
      if (neededBits <= dataBitsCap) {
        return v;
      }
    }
    throw new RangeError(
      `QR data too long (${byteLen} bytes) for ECC level ${ecc} (max Version ${MAX_VERSION})`
    );
  }

  // GF(256) multiplication modulo x^8 + x^4 + x^3 + x^2 + 1 (0x11d)
  function gfMul(x, y) {
    let z = 0;
    for (let i = 7; i >= 0; i--) {
      z = (z << 1) ^ ((z >>> 7) * 0x11d);
      z ^= ((y >>> i) & 1) * x;
    }
    return z;
  }

  function rsComputeDivisor(degree) {
    const result = new Uint8Array(degree);
    result[degree - 1] = 1;
    let root = 1;
    for (let i = 0; i < degree; i++) {
      for (let j = 0; j < result.length; j++) {
        result[j] = gfMul(result[j], root);
        if (j + 1 < result.length) {
          result[j] ^= result[j + 1];
        }
      }
      root = gfMul(root, 0x02);
    }
    return result;
  }

  function rsComputeRemainder(data, divisor) {
    const result = new Uint8Array(divisor.length);
    for (let i = 0; i < data.length; i++) {
      const factor = data[i] ^ result[0];
      for (let j = 0; j < result.length - 1; j++) {
        result[j] = result[j + 1] ^ gfMul(divisor[j], factor);
      }
      result[result.length - 1] = gfMul(divisor[result.length - 1], factor);
    }
    return result;
  }

  function appendBits(bitBuf, value, length) {
    for (let i = length - 1; i >= 0; i--) {
      bitBuf.push((value >>> i) & 1);
    }
  }

  function buildDataCodewords(bytes, version, ecc) {
    const capacityBits = getNumDataCodewords(version, ecc) * 8;
    const bits = [];
    // Mode indicator: Byte mode = 0100
    appendBits(bits, 0x4, 4);
    // Character count indicator
    appendBits(bits, bytes.length, byteCountBits(version));
    // Data bytes
    for (let i = 0; i < bytes.length; i++) {
      appendBits(bits, bytes[i], 8);
    }
    // Terminator (up to 4 zero bits)
    appendBits(bits, 0, Math.min(4, capacityBits - bits.length));
    // Pad to byte boundary
    while (bits.length % 8 !== 0) {
      bits.push(0);
    }
    // Alternating pad codewords 0xEC, 0x11
    for (let padIdx = 0; bits.length < capacityBits; padIdx++) {
      appendBits(bits, padIdx % 2 === 0 ? 0xec : 0x11, 8);
    }

    const codewords = new Uint8Array(bits.length / 8);
    for (let i = 0; i < bits.length; i++) {
      codewords[i >>> 3] = (codewords[i >>> 3] << 1) | bits[i];
    }
    return codewords;
  }

  function addEccAndInterleave(dataCodewords, version, ecc) {
    const numBlocks = NUM_EC_BLOCKS[ecc][version];
    const blockEccLen = ECC_CODEWORDS_PER_BLOCK[ecc][version];
    const rawCodewords = Math.floor(getNumRawDataModules(version) / 8);
    const numShortBlocks = numBlocks - (rawCodewords % numBlocks);
    const shortBlockLen = Math.floor(rawCodewords / numBlocks);

    const rsDiv = rsComputeDivisor(blockEccLen);
    const blocks = [];
    let offset = 0;

    for (let i = 0; i < numBlocks; i++) {
      const dataLen = shortBlockLen - blockEccLen + (i < numShortBlocks ? 0 : 1);
      const dat = dataCodewords.subarray(offset, offset + dataLen);
      offset += dataLen;
      const eccBytes = rsComputeRemainder(dat, rsDiv);
      blocks.push({ dat, ecc: eccBytes });
    }

    const result = [];
    const maxDataLen = shortBlockLen - blockEccLen + 1;
    for (let i = 0; i < maxDataLen; i++) {
      for (let b = 0; b < blocks.length; b++) {
        if (i < blocks[b].dat.length) {
          result.push(blocks[b].dat[i]);
        }
      }
    }
    for (let i = 0; i < blockEccLen; i++) {
      for (let b = 0; b < blocks.length; b++) {
        result.push(blocks[b].ecc[i]);
      }
    }
    return new Uint8Array(result);
  }

  function createMatrix(size) {
    const m = new Array(size);
    for (let r = 0; r < size; r++) {
      m[r] = new Array(size).fill(false);
    }
    return m;
  }

  function drawFunctionPatterns(modules, isFunction, version) {
    const size = modules.length;

    function setFn(r, c, isDark) {
      if (r >= 0 && r < size && c >= 0 && c < size) {
        modules[r][c] = isDark;
        isFunction[r][c] = true;
      }
    }

    // Timing patterns
    for (let i = 0; i < size; i++) {
      setFn(6, i, i % 2 === 0);
      setFn(i, 6, i % 2 === 0);
    }

    // 3 Finder patterns + 1-module white separators
    function drawFinder(cx, cy) {
      for (let dy = -4; dy <= 4; dy++) {
        for (let dx = -4; dx <= 4; dx++) {
          const dist = Math.max(Math.abs(dx), Math.abs(dy));
          const isDark = dist !== 2 && dist !== 4;
          setFn(cy + dy, cx + dx, isDark);
        }
      }
    }
    drawFinder(3, 3);
    drawFinder(size - 4, 3);
    drawFinder(3, size - 4);

    // Alignment patterns
    const alignPos = getAlignmentPositions(version);
    const numAlign = alignPos.length;
    for (let i = 0; i < numAlign; i++) {
      for (let j = 0; j < numAlign; j++) {
        if (
          (i === 0 && j === 0) ||
          (i === 0 && j === numAlign - 1) ||
          (i === numAlign - 1 && j === 0)
        ) {
          continue;
        }
        const cy = alignPos[i];
        const cx = alignPos[j];
        for (let dy = -2; dy <= 2; dy++) {
          for (let dx = -2; dx <= 2; dx++) {
            const dist = Math.max(Math.abs(dx), Math.abs(dy));
            setFn(cy + dy, cx + dx, dist !== 1);
          }
        }
      }
    }

    // Reserve format information areas (placeholder, rewritten after mask selection)
    drawFormatBits(modules, isFunction, "L", 0);

    // Version information for v >= 7
    if (version >= 7) {
      let rem = version;
      for (let i = 0; i < 12; i++) {
        rem = (rem << 1) ^ ((rem >>> 11) * 0x1f25);
      }
      const bits = (version << 12) | rem;
      for (let i = 0; i < 18; i++) {
        const bit = ((bits >>> i) & 1) !== 0;
        const a = size - 11 + (i % 3);
        const b = Math.floor(i / 3);
        setFn(a, b, bit);
        setFn(b, a, bit);
      }
    }
  }

  function drawFormatBits(modules, isFunction, ecc, mask) {
    const size = modules.length;
    const data = (ECC_FORMAT_BITS[ecc] << 3) | mask;
    let rem = data;
    for (let i = 0; i < 10; i++) {
      rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
    }
    const bits = ((data << 10) | rem) ^ 0x5412;

    function setFmt(r, c, isDark) {
      modules[r][c] = isDark;
      isFunction[r][c] = true;
    }

    // First copy (around top-left finder)
    for (let i = 0; i <= 5; i++) setFmt(i, 8, ((bits >>> i) & 1) !== 0);
    setFmt(7, 8, ((bits >>> 6) & 1) !== 0);
    setFmt(8, 8, ((bits >>> 7) & 1) !== 0);
    setFmt(8, 7, ((bits >>> 8) & 1) !== 0);
    for (let i = 9; i < 15; i++) setFmt(8, 14 - i, ((bits >>> i) & 1) !== 0);

    // Second copy (top-right and bottom-left)
    for (let i = 0; i < 8; i++) setFmt(8, size - 1 - i, ((bits >>> i) & 1) !== 0);
    for (let i = 8; i < 15; i++) setFmt(size - 15 + i, 8, ((bits >>> i) & 1) !== 0);

    // Fixed dark module
    setFmt(size - 8, 8, true);
  }

  function drawCodewords(modules, isFunction, codewords) {
    const size = modules.length;
    let bitIdx = 0;
    const totalBits = codewords.length * 8;

    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < size; vert++) {
        for (let j = 0; j < 2; j++) {
          const x = right - j;
          const upward = ((right + 1) & 2) === 0;
          const y = upward ? size - 1 - vert : vert;
          if (!isFunction[y][x] && bitIdx < totalBits) {
            modules[y][x] = ((codewords[bitIdx >>> 3] >>> (7 - (bitIdx & 7))) & 1) !== 0;
            bitIdx++;
          }
        }
      }
    }
  }

  function applyMask(modules, isFunction, mask) {
    const size = modules.length;
    for (let r = 0; r < size; r++) {
      for (let c = 0; c < size; c++) {
        if (isFunction[r][c]) continue;
        let invert = false;
        switch (mask) {
          case 0: invert = (r + c) % 2 === 0; break;
          case 1: invert = r % 2 === 0; break;
          case 2: invert = c % 3 === 0; break;
          case 3: invert = (r + c) % 3 === 0; break;
          case 4: invert = (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0; break;
          case 5: invert = ((r * c) % 2) + ((r * c) % 3) === 0; break;
          case 6: invert = (((r * c) % 2) + ((r * c) % 3)) % 2 === 0; break;
          case 7: invert = (((r + c) % 2) + ((r * c) % 3)) % 2 === 0; break;
        }
        if (invert) {
          modules[r][c] = !modules[r][c];
        }
      }
    }
  }

  function computePenaltyScore(modules) {
    const size = modules.length;
    let score = 0;

    // N1: Adjacent modules in row/col having same color
    for (let r = 0; r < size; r++) {
      let runColor = modules[r][0];
      let runLen = 1;
      for (let c = 1; c < size; c++) {
        if (modules[r][c] === runColor) {
          runLen++;
          if (runLen === 5) score += 3;
          else if (runLen > 5) score += 1;
        } else {
          runColor = modules[r][c];
          runLen = 1;
        }
      }
    }
    for (let c = 0; c < size; c++) {
      let runColor = modules[0][c];
      let runLen = 1;
      for (let r = 1; r < size; r++) {
        if (modules[r][c] === runColor) {
          runLen++;
          if (runLen === 5) score += 3;
          else if (runLen > 5) score += 1;
        } else {
          runColor = modules[r][c];
          runLen = 1;
        }
      }
    }

    // N2: 2x2 blocks of same color
    for (let r = 0; r < size - 1; r++) {
      for (let c = 0; c < size - 1; c++) {
        const color = modules[r][c];
        if (
          color === modules[r][c + 1] &&
          color === modules[r + 1][c] &&
          color === modules[r + 1][c + 1]
        ) {
          score += 3;
        }
      }
    }

    // N3: Finder-like 1:1:3:1:1 patterns with 4 light modules on either side
    function countFinderLike(line) {
      let hits = 0;
      for (let i = 0; i <= line.length - 11; i++) {
        const p1 =
          line[i] &&
          !line[i + 1] &&
          line[i + 2] &&
          line[i + 3] &&
          line[i + 4] &&
          !line[i + 5] &&
          line[i + 6] &&
          !line[i + 7] &&
          !line[i + 8] &&
          !line[i + 9] &&
          !line[i + 10];
        const p2 =
          !line[i] &&
          !line[i + 1] &&
          !line[i + 2] &&
          !line[i + 3] &&
          line[i + 4] &&
          !line[i + 5] &&
          line[i + 6] &&
          line[i + 7] &&
          line[i + 8] &&
          !line[i + 9] &&
          line[i + 10];
        if (p1 || p2) hits++;
      }
      return hits * 40;
    }

    for (let r = 0; r < size; r++) {
      score += countFinderLike(modules[r]);
    }
    const colBuf = new Array(size);
    for (let c = 0; c < size; c++) {
      for (let r = 0; r < size; r++) colBuf[r] = modules[r][c];
      score += countFinderLike(colBuf);
    }

    // N4: Balance of dark and light modules
    let dark = 0;
    for (let r = 0; r < size; r++) {
      for (let c = 0; c < size; c++) {
        if (modules[r][c]) dark++;
      }
    }
    const total = size * size;
    const k = Math.floor(Math.abs(dark * 20 - total * 10) / total);
    score += k * 10;

    return score;
  }

  function encode(text, options) {
    const opts = options || {};
    const ecc = String(opts.ecc || "M").toUpperCase();
    if (!(ecc in ECC_FORMAT_BITS)) {
      throw new RangeError(`Unsupported ECC level: ${ecc}`);
    }

    const bytes = utf8Bytes(String(text || ""));
    const version = chooseVersion(bytes.length, ecc);
    const size = version * 4 + 17;

    const dataCW = buildDataCodewords(bytes, version, ecc);
    const allCW = addEccAndInterleave(dataCW, version, ecc);

    const modules = createMatrix(size);
    const isFunction = createMatrix(size);

    drawFunctionPatterns(modules, isFunction, version);
    drawCodewords(modules, isFunction, allCW);

    let bestMask = 0;
    let minPenalty = Infinity;
    for (let mask = 0; mask < 8; mask++) {
      applyMask(modules, isFunction, mask);
      drawFormatBits(modules, isFunction, ecc, mask);
      const penalty = computePenaltyScore(modules);
      if (penalty < minPenalty) {
        minPenalty = penalty;
        bestMask = mask;
      }
      applyMask(modules, isFunction, mask); // undo XOR mask
    }

    applyMask(modules, isFunction, bestMask);
    drawFormatBits(modules, isFunction, ecc, bestMask);

    return {
      version,
      size,
      ecc,
      mask: bestMask,
      modules,
    };
  }

  function escapeXmlAttr(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function toSVG(text, options) {
    const opts = options || {};
    const qr = encode(text, { ecc: opts.ecc || "M" });
    const margin = Number.isInteger(opts.margin) && opts.margin >= 0 ? opts.margin : 4;
    const dark = opts.dark || "#111827";
    const light = opts.light || "#ffffff";
    const pixelSize = Number(opts.size) > 0 ? Number(opts.size) : 240;
    const total = qr.size + margin * 2;

    const parts = [];
    for (let r = 0; r < qr.size; r++) {
      const row = qr.modules[r];
      let c = 0;
      while (c < qr.size) {
        if (!row[c]) {
          c++;
          continue;
        }
        const start = c;
        while (c < qr.size && row[c]) c++;
        const runLen = c - start;
        parts.push(`M${start + margin},${r + margin}h${runLen}v1h-${runLen}z`);
      }
    }

    const ariaLabel = escapeXmlAttr(opts.title || "二维码");
    return (
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" ` +
      `width="${pixelSize}" height="${pixelSize}" role="img" aria-label="${ariaLabel}" ` +
      `shape-rendering="crispEdges">` +
      `<rect width="${total}" height="${total}" fill="${escapeXmlAttr(light)}"/>` +
      `<path d="${parts.join("")}" fill="${escapeXmlAttr(dark)}"/>` +
      `</svg>`
    );
  }

  function renderToCanvas(canvas, text, options) {
    if (!canvas || typeof canvas.getContext !== "function") {
      throw new TypeError("A valid HTMLCanvasElement is required");
    }
    const opts = options || {};
    const qr = encode(text, { ecc: opts.ecc || "M" });
    const margin = Number.isInteger(opts.margin) && opts.margin >= 0 ? opts.margin : 4;
    const scale = Number(opts.scale) > 0 ? Math.floor(Number(opts.scale)) : 6;
    const dark = opts.dark || "#111827";
    const light = opts.light || "#ffffff";

    const total = qr.size + margin * 2;
    canvas.width = total * scale;
    canvas.height = total * scale;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = light;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = dark;
    for (let r = 0; r < qr.size; r++) {
      for (let c = 0; c < qr.size; c++) {
        if (qr.modules[r][c]) {
          ctx.fillRect((c + margin) * scale, (r + margin) * scale, scale, scale);
        }
      }
    }
    return qr;
  }

  return {
    encode,
    toSVG,
    renderToCanvas,
    _internal: {
      getAlignmentPositions,
      getNumRawDataModules,
      getNumDataCodewords,
      gfMul,
      rsComputeDivisor,
      rsComputeRemainder,
      ECC_CODEWORDS_PER_BLOCK,
      NUM_EC_BLOCKS,
    },
  };
});
