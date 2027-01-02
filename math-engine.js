/* ==========================================================================
   ARIA Showcase — Safe Recursive-Descent Math AST Evaluator (Zero eval())
   Mirrors ARIA's core/canvas_schema.py SafeMathExpression & widgets.js design.
   ========================================================================== */

const SAFE_CONSTS = {
  pi: Math.PI,
  e: Math.E,
  tau: Math.PI * 2,
};

const SAFE_FUNCS = {
  sin: Math.sin,
  cos: Math.cos,
  tan: Math.tan,
  asin: Math.asin,
  acos: Math.acos,
  atan: Math.atan,
  sinh: Math.sinh,
  cosh: Math.cosh,
  tanh: Math.tanh,
  exp: Math.exp,
  log: (v) => (v > 0 ? Math.log(v) : NaN),
  ln: (v) => (v > 0 ? Math.log(v) : NaN),
  log10: (v) => (v > 0 ? Math.log10(v) : NaN),
  sqrt: (v) => (v >= 0 ? Math.sqrt(v) : NaN),
  abs: Math.abs,
  floor: Math.floor,
  ceil: Math.ceil,
  round: Math.round,
};

const RESERVED_IDS = new Set([
  "eval", "exec", "window", "document", "globalthis", "function",
  "constructor", "__proto__", "prototype", "__import__", "__builtins__",
  "open", "getattr", "setattr", "globals", "locals", "compile",
]);

/**
 * Normalizes implicit multiplication such as `2x`, `ax`, `3sin(x)`, `x(x+1)`
 * while preserving named function calls and scientific notation.
 */
function preprocessExpression(raw, paramNames) {
  let s = String(raw || "").trim().replace(/\^/g, "**");
  if (!s) throw new Error("Expression is empty.");
  if (s.length > 160) throw new Error("Expression exceeds 160 characters.");

  // Disallow dangerous punctuation
  if (/[^a-zA-Z0-9_+\-*/().,\s]/.test(s)) {
    throw new Error("Unsupported character in expression.");
  }

  // Insert * between number and identifier/paren: 2x -> 2*x, 2( -> 2*(
  s = s.replace(/(\d)([a-zA-Z(])/g, (m, d, next) => (next === "e" || next === "E" ? m : `${d}*${next}`));
  // Insert * between closing paren and identifier/number/paren
  s = s.replace(/\)\s*([a-zA-Z0-9(])/g, ")*$1");

  // Insert * for known single-letter implicit products like `ax` -> `a*x`, `bx` -> `b*x`
  const singleVars = new Set(["x", ...paramNames.filter((p) => p.length === 1)]);
  s = s.replace(/\b([a-zA-Z]{2})\b/g, (word) => {
    const low = word.toLowerCase();
    if (SAFE_FUNCS[low] || SAFE_CONSTS[low] !== undefined || paramNames.includes(word)) {
      return word;
    }
    if (singleVars.has(word[0]) && singleVars.has(word[1])) {
      return `${word[0]}*${word[1]}`;
    }
    return word;
  });

  return s;
}

function tokenize(expr) {
  const tokens = [];
  let i = 0;
  while (i < expr.length) {
    const ch = expr[i];
    if (/\s/.test(ch)) {
      i++;
      continue;
    }
    if (ch === "*" && expr[i + 1] === "*") {
      tokens.push({ type: "op", value: "**" });
      i += 2;
      continue;
    }
    if ("+-*/(),".includes(ch)) {
      tokens.push({ type: ch === "(" || ch === ")" || ch === "," ? ch : "op", value: ch });
      i++;
      continue;
    }
    if (/\d|\./.test(ch)) {
      let num = "";
      let dotSeen = false;
      while (i < expr.length && (/\d/.test(expr[i]) || (expr[i] === "." && !dotSeen))) {
        if (expr[i] === ".") dotSeen = true;
        num += expr[i++];
      }
      if ((expr[i] === "e" || expr[i] === "E") && /[+\-\d]/.test(expr[i + 1] || "")) {
        num += expr[i++];
        if (expr[i] === "+" || expr[i] === "-") num += expr[i++];
        while (i < expr.length && /\d/.test(expr[i])) num += expr[i++];
      }
      const val = Number(num);
      if (!Number.isFinite(val)) throw new Error(`Invalid number literal: ${num}`);
      tokens.push({ type: "num", value: val });
      continue;
    }
    if (/[a-zA-Z_]/.test(ch)) {
      let id = "";
      while (i < expr.length && /[a-zA-Z0-9_]/.test(expr[i])) id += expr[i++];
      if (RESERVED_IDS.has(id.toLowerCase())) {
        throw new Error(`Reserved identifier rejected: ${id}`);
      }
      tokens.push({ type: "id", value: id });
      continue;
    }
    throw new Error(`Unexpected token: ${ch}`);
  }
  return tokens;
}

/**
 * Compiles a math expression into a pure callable `(vars) => number`
 * without `eval`, `Function`, or dynamic code generation.
 */
export function compileSafeExpr(raw, allowedParams = []) {
  const normalized = preprocessExpression(raw, allowedParams);
  const tokens = tokenize(normalized);
  let pos = 0;

  const peek = () => tokens[pos];
  const consume = () => tokens[pos++];

  function parseExpression() {
    let left = parseTerm();
    while (peek()?.type === "op" && (peek().value === "+" || peek().value === "-")) {
      const op = consume().value;
      const right = parseTerm();
      const l = left;
      const r = right;
      left = op === "+" ? (v) => l(v) + r(v) : (v) => l(v) - r(v);
    }
    return left;
  }

  function parseTerm() {
    let left = parseUnary();
    while (peek()?.type === "op" && (peek().value === "*" || peek().value === "/")) {
      const op = consume().value;
      const right = parseUnary();
      const l = left;
      const r = right;
      left = op === "*" ? (v) => l(v) * r(v) : (v) => {
        const denom = r(v);
        return Math.abs(denom) < 1e-12 ? NaN : l(v) / denom;
      };
    }
    return left;
  }

  function parseUnary() {
    if (peek()?.type === "op" && peek().value === "+") {
      consume();
      return parseUnary();
    }
    if (peek()?.type === "op" && peek().value === "-") {
      consume();
      const operand = parseUnary();
      return (v) => -operand(v);
    }
    return parsePower();
  }

  function parsePower() {
    const base = parsePrimary();
    if (peek()?.type === "op" && peek().value === "**") {
      consume();
      const exp = parseUnary();
      return (v) => {
        const b = base(v);
        const e = exp(v);
        if (Math.abs(e) > 12) return NaN;
        return Math.pow(b, e);
      };
    }
    return base;
  }

  function parsePrimary() {
    const tok = peek();
    if (!tok) throw new Error("Unexpected end of expression.");

    if (tok.type === "num") {
      consume();
      const val = tok.value;
      return () => val;
    }

    if (tok.type === "(") {
      consume();
      const node = parseExpression();
      if (peek()?.type !== ")") throw new Error("Missing closing parenthesis.");
      consume();
      return node;
    }

    if (tok.type === "id") {
      consume();
      const name = tok.value;
      const low = name.toLowerCase();

      if (peek()?.type === "(") {
        const fn = SAFE_FUNCS[low];
        if (!fn) throw new Error(`Unsupported function: ${name}`);
        consume();
        const arg = parseExpression();
        if (peek()?.type !== ")") throw new Error(`Missing ')' after ${name}(`);
        consume();
        return (v) => fn(arg(v));
      }

      if (name === "x" || allowedParams.includes(name)) {
        return (v) => (Number.isFinite(v[name]) ? v[name] : NaN);
      }
      if (Object.prototype.hasOwnProperty.call(SAFE_CONSTS, low)) {
        const c = SAFE_CONSTS[low];
        return () => c;
      }
      throw new Error(`Unknown identifier: ${name}`);
    }

    throw new Error(`Unexpected token: ${tok.value}`);
  }

  const fn = parseExpression();
  if (pos !== tokens.length) {
    throw new Error(`Unexpected trailing token: ${tokens[pos].value}`);
  }

  return {
    normalized,
    evaluate(vars) {
      try {
        const out = fn(vars);
        return Number.isFinite(out) && Math.abs(out) < 1e9 ? out : NaN;
      } catch {
        return NaN;
      }
    },
  };
}

/**
 * Computes periodic target & Fourier partial sum series up to N harmonics.
 */
export function computeFourierSeries({ waveform = "square", harmonics = 5, freq = 1, amp = 1, samples = 360 }) {
  const xMin = 0;
  const xMax = 2;
  const pts = [];

  for (let i = 0; i <= samples; i++) {
    const t = xMin + ((xMax - xMin) * i) / samples;
    const phase = 2 * Math.PI * freq * t;
    const frac = ((freq * t) % 1 + 1) % 1;

    let target = 0;
    let sum = 0;
    let fundamental = 0;

    if (waveform === "square") {
      target = frac < 0.5 ? amp : -amp;
      fundamental = (4 * amp / Math.PI) * Math.sin(phase);
      for (let k = 0; k < harmonics; k++) {
        const n = 2 * k + 1;
        sum += (4 * amp / (Math.PI * n)) * Math.sin(n * phase);
      }
    } else if (waveform === "sawtooth") {
      target = amp * (2 * frac - 1);
      fundamental = (-2 * amp / Math.PI) * Math.sin(phase);
      for (let n = 1; n <= harmonics; n++) {
        sum += (-2 * amp / (Math.PI * n)) * Math.sin(n * phase);
      }
    } else if (waveform === "triangle") {
      target = frac < 0.25
        ? amp * (4 * frac)
        : frac < 0.75
          ? amp * (2 - 4 * frac)
          : amp * (4 * frac - 4);
      fundamental = (8 * amp / (Math.PI * Math.PI)) * Math.sin(phase);
      for (let k = 0; k < harmonics; k++) {
        const n = 2 * k + 1;
        const sign = k % 2 === 0 ? 1 : -1;
        sum += (8 * amp / (Math.PI * Math.PI)) * (sign / (n * n)) * Math.sin(n * phase);
      }
    } else {
      // 25% duty cycle pulse train
      const duty = 0.25;
      target = frac < duty ? amp : 0;
      const a0 = amp * duty;
      sum = a0;
      fundamental = a0 + (2 * amp / Math.PI) * Math.sin(Math.PI * duty) * Math.cos(phase - Math.PI * duty);
      for (let n = 1; n <= harmonics; n++) {
        sum += (2 * amp / (Math.PI * n)) * Math.sin(n * Math.PI * duty) * Math.cos(n * (phase - Math.PI * duty));
      }
    }

    pts.push({ t, target, sum, fundamental });
  }

  return pts;
}
