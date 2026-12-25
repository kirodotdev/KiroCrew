/**
 * Point-only activation: arrival and packed hold are uploaded once per recall.
 * The clock uniforms drive the strike, brightness flickers and shared afterglow.
 * A search uses the same two buffers its own way (SEARCH_GLSL): each hit lights
 * at its rank's moment and the best ten flash once, while the rest fade back
 * together. A hit is its own mark made bright: no size, shape or glow changes.
 * shortcut: the dev pre-bundle omits this transform; verify with a built preview
 * until Vite's pre-bundle supports the same hook. Without it kcInk is unread,
 * so the tab passes the ink through cosmos.gl's own `pointOpacity` instead;
 * cosmos.gl hands that to the ring shader too, so there the hover and focus
 * ring follow the ink, and the links take their zoom's ink when it settles.
 */
const MARKER = '// kiro-crew: graph activity'
const UNIFORM_TYPES = '          kcClock: "vec4<f32>",\n          kcCentre: "vec4<f32>",\n          kcLight: "vec4<f32>",\n          kcSearch: "vec4<f32>",\n          kcInk: "f32"'
const UNIFORM_DEFAULTS = '          kcClock: [0, 0, 0, 0],\n          kcCentre: [0, 0, 0, 0],\n          kcLight: [0, 0, 0, 0],\n          kcSearch: [0, 0, 0, -1],\n          kcInk: 1'
const UNIFORM_READS = '      kcClock: t.kcActivity ? t.kcActivity.clock : [0, 0, 0, 0],\n      kcCentre: t.kcActivity ? t.kcActivity.centre : [0, 0, 0, 0],\n      kcLight: t.kcActivity ? t.kcActivity.light : [0, 0, 0, 0],\n      kcSearch: t.kcActivity ? t.kcActivity.search : [0, 0, 0, -1],\n      kcInk: t.kcActivity ? t.kcActivity.ink : 1'

/**
 * The memories view's ink (kcInk: one opacity for every dot at this zoom,
 * graphView.ts `viewInk`), sent each frame with the camera. It scales the
 * point's own alpha before the search and recall lights read that alpha, so
 * a lit hit and a recall flash reach the same brightness at every zoom.
 * cosmos.gl's `pointOpacity` would scale the lit result too.
 */
export const INK_GLSL = `
  pointColor.a *= kcInk;
`

/** GLSL float literals. */
const f = n => (Number.isInteger(n) ? n.toFixed(1) : String(n))
/** The search timings in ms; graphSearchLight.ts plans with the same numbers (a test pins them). */
export const SEARCH = { RISE_MS: 220, DIM_MS: 1120, EXIT_MS: 380, PULSE_MS: 700 }

/**
 * A search (kcSearch: start ms, mode 1 moving or 2 settled, how dim the graph
 * already was, exit start ms or -1). Per point: imageIndex is when it lights
 * (-1 for no hit, -2 for a mark a clicked memory keeps, which the search does
 * not dim), imageSize its glow 0..1 plus 1 when it pulses. Every factor
 * scales by the exit, so clearing a search returns each mark as it was.
 */
export const SEARCH_GLSL = `
  if (kcSearch.y > 0.5) {
    float settled = step(1.5, kcSearch.y);
    float kcT = kcClock.x;
    float exitK = kcSearch.w < 0.0 ? 1.0 : 1.0 - (1.0 - pow(1.0 - clamp((kcT - kcSearch.w) / ${f(SEARCH.EXIT_MS)}, 0.0, 1.0), 3.0));
    float dimT = mix(clamp((kcT - kcSearch.x) / ${f(SEARCH.DIM_MS)}, 0.0, 1.0), 1.0, settled);
    float dim = mix(kcSearch.z, 1.0, 1.0 - pow(1.0 - dimT, 3.0)) * exitK * step(-1.5, imageIndex);
    float luma = dot(pointColor.rgb, vec3(0.2126, 0.7152, 0.0722));
    vec3 base = pointColor.rgb;
    float baseA = pointColor.a;
    pointColor.rgb = mix(base, vec3(luma), 0.8 * dim);
    pointColor.a = mix(baseA, min(baseA, 0.1), dim);
    if (imageIndex >= 0.0) {
      float pulses = step(1.0, imageSize);
      float glow = clamp(imageSize - pulses, 0.0, 1.0);
      float age = kcT - imageIndex;
      float hit = mix(smoothstep(0.0, ${f(SEARCH.RISE_MS)}, age), 1.0, settled) * exitK;
      float pAge = age - ${f(SEARCH.RISE_MS)} * 0.5;
      float pulse = pulses * (1.0 - settled) * exitK
        * (pAge < 0.0 ? 0.0 : pAge < 90.0 ? smoothstep(0.0, 90.0, pAge) : exp(-(pAge - 90.0) / 200.0))
        * (1.0 - smoothstep(${f(SEARCH.PULSE_MS)} - 150.0, ${f(SEARCH.PULSE_MS)}, pAge));
      float low = min(base.r, min(base.g, base.b));
      float high = max(base.r, max(base.g, base.b));
      vec3 hue = (base - low) / max(0.001, high - low);
      float lightness = (high + low) * 0.5;
      vec3 lightLit = vec3(lightness) + (1.0 - abs(2.0 * lightness - 1.0)) * 0.98 * (hue - 0.5);
      vec3 darkLit = mix(vec3(0.03), vec3(1.0), hue);
      vec3 lit = high - low < 0.01 ? base : mix(lightLit, darkLit, kcLight.w);
      // A held hit keeps its topic's colour, a step brighter on dark and deeper
      // on light; only the pulse reaches the full lit colour and a flare.
      vec3 toward = mix(base, lit, 0.3 + 0.25 * glow);
      vec3 held = mix(toward * 0.85, mix(toward, vec3(1.0), 0.12), kcLight.w);
      vec3 flare = mix(lit, mix(lit * 0.75, vec3(1.0), kcLight.w), 0.3);
      pointColor.rgb = mix(pointColor.rgb, mix(held, flare, min(1.0, pulse)), hit);
      pointColor.a = mix(pointColor.a, max(baseA, 0.75 + 0.25 * glow), hit);
    }
  }
`

/**
 * A recalled memory's lit colour keeps its OKLab lightness and hue, but its
 * OKLCH chroma stops at RECALL_CHROMA_GAIN times the resting dot's: a
 * full-saturation hue would glow against the muted topic colours. Only the recall
 * light reads this; a search hit, a hover and a focus keep their own colours.
 */
export const RECALL_CHROMA_GAIN = 1.6

/** OKLab's matrices (Björn Ottosson), rows: linear sRGB to LMS, cube-rooted LMS to
 *  Lab, and back. The shader and `capRecallChroma` read the same numbers. */
const TO_LMS = [0.4122214708, 0.5363325363, 0.0514459929, 0.2119034982, 0.6806995451, 0.1073969566, 0.0883024619, 0.2817188376, 0.6299787005]
const TO_LAB = [0.2104542553, 0.793617785, -0.0040720468, 1.9779984951, -2.428592205, 0.4505937099, 0.0259040371, 0.7827717662, -0.808675766]
const FROM_LAB = [1, 0.3963377774, 0.2158037573, 1, -0.1055613458, -0.0638541728, 1, -0.0894841775, -1.291485548]
const FROM_LMS = [4.0767416621, -3.3077115913, 0.2309699292, -1.2684380046, 2.6097574011, -0.3413193965, -0.0041960863, -0.7034186147, 1.707614701]
// `v * mat3(rows)` in GLSL is the row-major product, as `rows x v` below.
const mat = m => `mat3(${m.map(f).join(', ')})`
const times = (m, v) => [0, 1, 2].map(r => m[r * 3] * v[0] + m[r * 3 + 1] * v[1] + m[r * 3 + 2] * v[2])

/** sRGB to OKLab and back, as GLSL expression macros over a vec3. */
const OKLAB_GLSL = `
#define KC_LIN(c) mix((c) / 12.92, pow(((c) + 0.055) / 1.055, vec3(2.4)), step(vec3(0.04045), (c)))
#define KC_LAB(c) (pow(max(KC_LIN(c) * ${mat(TO_LMS)}, vec3(0.0)), vec3(1.0 / 3.0)) * ${mat(TO_LAB)})
#define KC_CUBE(v) (sign(v) * pow(abs(v), vec3(3.0)))
#define KC_SRGB(lin) mix((lin) * 12.92, 1.055 * pow(max(lin, vec3(0.0)), vec3(1.0 / 2.4)) - 0.055, step(vec3(0.0031308), (lin)))
#define KC_RGB(lab) clamp(KC_SRGB(KC_CUBE((lab) * ${mat(FROM_LAB)}) * ${mat(FROM_LMS)}), 0.0, 1.0)
`

const toLab = rgb => times(TO_LAB, times(TO_LMS, rgb.map(c => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))).map(x => Math.cbrt(Math.max(0, x))))
const fromLab = lab => times(FROM_LMS, times(FROM_LAB, lab).map(x => x ** 3))
  .map(x => Math.min(1, Math.max(0, x <= 0.0031308 ? x * 12.92 : 1.055 * Math.max(0, x) ** (1 / 2.4) - 0.055)))

/** The shader's chroma cap in JS, for tests: `lit` (sRGB 0-1) with its OKLab
 *  chroma at most RECALL_CHROMA_GAIN times that of `rest`. */
export function capRecallChroma(rest, lit, gain = RECALL_CHROMA_GAIN) {
  const cap = Math.hypot(...toLab(rest).slice(1)) * gain, lab = toLab(lit), c = Math.hypot(lab[1], lab[2])
  return c > cap ? fromLab([lab[0], lab[1] * (cap / c), lab[2] * (cap / c)]) : lit
}

/** GLSL that caps the chroma of the colour `v` at `kcCap`, keeping its OKLab lightness and hue. */
const capChroma = v => `
    {
      vec3 kcLab = KC_LAB(${v});
      float kcC = length(kcLab.yz);
      if (kcC > kcCap) ${v} = KC_RGB(vec3(kcLab.x, kcLab.yz * (kcCap / kcC)));
    }`

export const ACTIVITY_GLSL = `
  ${MARKER}${OKLAB_GLSL}
  if (imageIndex >= 0.0 && kcLight.z > 0.0 && kcSearch.y < 0.5) {
    float kcCap = length(KC_LAB(pointColor.rgb).yz) * ${f(RECALL_CHROMA_GAIN)};
    float age = kcClock.x - imageIndex;
    // Negative packed hold identifies the compact seed, fully lit on first draw.
    float hold = floor(abs(imageSize));
    float riseMs = imageSize < 0.0 ? 0.0 : kcLight.x;
    float rise = imageSize < 0.0 ? step(0.0, age) : smoothstep(0.0, riseMs, age);
    float fade = clamp((age - riseMs - hold) / kcLight.z, 0.0, 1.0);
    float tail = (exp(-2.5 * fade) - exp(-2.5)) / (1.0 - exp(-2.5));
    float kcA = rise * tail * fract(abs(imageSize));
    float low = min(pointColor.r, min(pointColor.g, pointColor.b));
    float high = max(pointColor.r, max(pointColor.g, pointColor.b));
    vec3 hue = (pointColor.rgb - low) / max(0.001, high - low);
    // HSL: retain hue and lightness, raise saturation to 98% on light themes.
    float lightness = (high + low) * 0.5;
    float chroma = (1.0 - abs(2.0 * lightness - 1.0)) * 0.98;
    vec3 lightLit = vec3(lightness) + chroma * (hue - 0.5);
    vec3 darkLit = mix(vec3(0.03), vec3(1.0), hue);
    vec3 lit = mix(lightLit, darkLit, kcLight.w);
    if (high - low < 0.01) lit = pointColor.rgb;${capChroma('lit')}
    float flashAge = age - riseMs - hold + 320.0;
    float flash;
    if (flashAge < 0.0) flash = 0.0;
    else if (flashAge < 60.0) {
      float p = flashAge / 60.0 - 1.0;
      flash = 1.0 + 2.70158 * p * p * p + 1.70158 * p * p;
    }
    else if (flashAge < 100.0) flash = 1.0 - 0.78 * (flashAge - 60.0) / 40.0;
    else if (flashAge < 120.0) flash = 0.22;
    else if (flashAge < 140.0) flash = 0.22 + 0.5 * (flashAge - 120.0) / 20.0;
    else if (flashAge < 180.0) flash = 0.72 - 0.54 * (flashAge - 140.0) / 40.0;
    else if (flashAge < 220.0) flash = 0.18;
    else if (flashAge < 240.0) flash = 0.18 + 0.32 * (flashAge - 220.0) / 20.0;
    else if (flashAge < 320.0) flash = 0.5 - 0.25 * (flashAge - 240.0) / 80.0;
    else flash = 0.25 * tail;
    pointColor.rgb = mix(pointColor.rgb, lit, kcA);
    float flashL = 0.73;
    vec3 flashLit = vec3(flashL) + (1.0 - abs(2.0 * flashL - 1.0)) * 0.98 * (hue - 0.5);
    // The flash shows on dark only (kcLight.w): on light it is mixed in at no weight.
    if (kcLight.w > 0.0) ${capChroma('flashLit').trim()}
    pointColor.rgb = mix(pointColor.rgb, flashLit, min(1.0, flash) * kcLight.w);
    pointColor.a = mix(pointColor.a, 1.0, min(1.0, flash * 0.45));
    float sizeFlash = flashAge >= 60.0 ? tail : flash;
    pointSize *= 1.0 + kcCentre.z * kcA + 0.36 * sizeFlash;
  }
`

/** The upload the activity runner calls once per recall, added to cosmos.gl's Graph. */
export const SET_POINT_ACTIVITY = `  setPointActivity(at, strength) {
    if (this._isDestroyed || !this.points) return false;
    if (this.graph.pointsNumber !== at.length) {
      // New positions are staged for the next render: stage these with them, as the
      // stock setters do, so one render commits all three at the new count.
      this.graph.inputPointImageIndices = at;
      this.graph.inputPointImageSizes = strength;
      this.isPointImageIndicesUpdateNeeded = !0;
      this.isPointImageSizesUpdateNeeded = !0;
      return true;
    }
    this.graph.inputPointImageIndices = this.graph.pointImageIndices = at;
    this.graph.inputPointImageSizes = this.graph.pointImageSizes = strength;
    this.points.updateImageIndices();
    this.points.updateImageSizes();
    this.requestRender();
    return true;
  }
`

/**
 * Link colours for the links already drawn, on the GPU at once and with one draw
 * asked for. cosmos.gl's own `setLinkColors` only stages them for the next
 * `render()`, so a caller that recolours links on frames a running motion already
 * draws has no call that leaves that motion alone. The next draw uses exactly
 * these as the links' own colours; hover, focus and greying apply on top, as they
 * do after `setLinkColors`. cosmos.gl keeps the colours it replaced as the start
 * of a colour tween, so both ends get them, and a tween of link colours that is
 * running uses them from then on while its clock and every other motion run on.
 * Colours a `setLinkColors` staged and no `render()` has taken yet are replaced
 * by these. When it cannot upload (no device yet, links still waiting for a `render()`,
 * another link count) it keeps nothing and returns false: the caller tries again
 * on a later frame.
 */
export const SET_LINK_COLORS_NOW = `  setLinkColorsNow(colors) {
    if (this._isDestroyed || !this.lines || this.isLinksUpdateNeeded || this.graph.linksNumber * 4 !== colors.length) return false;
    this.graph.inputLinkColors = this.graph.linkColors = colors;
    this.lines.updateColor();
    const from = this.lines.sourceColorBuffer;
    if (from && !from.destroyed) from.write(colors);
    this.requestRender();
    return true;
  }
`

/**
 * A clicked memory's lines growing out of it (kcGrow: the clicked point's texel
 * x and y in the positions texture, the share of the curve drawn, and the index
 * of its first own line). A line at that index or after whose first end is that
 * point is drawn from it to `share` of its curve, so a topic link the memory is
 * the hub of, drawn before its own lines, keeps still:
 * the curve's own parameter is scaled, so the drawn part lies on the full
 * line's bow. At share 0 it is not drawn at all. The tab keeps the clicked
 * memory each line's first end (clickFocus.ts withClickedLinks) and sends the
 * share each frame (memoryGraph/linkGrow.ts); every other line reads 1.
 * shortcut: the fragment shader's `pos.x` stays unscaled, so a dash, an arrowhead
 * or an endpoint gradient would not follow a growing line; scale `pos.x` too if
 * the memory graph ever draws one.
 */
export const LINK_GROW_GLSL = `
  float kcG = linkIndices >= kcGrow.w && all(equal(pointA, kcGrow.xy)) ? kcGrow.z : 1.0;
  if (kcG <= 0.0) {
    gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
    return;
  }
  float t = position.x * kcG;
`
/** The tab's growth (config `kcGrow`) as the uniform, for a store `s`: no growth when it has none. */
const growRead = (config, store) => `kcGrow: ${config}.kcGrow ? ${config}.kcGrow.uniform(${store}.pointsTextureSize) : [-1, -1, 1, 0]`

/** cosmos.gl's pointerenter, rewritten: a finger is no hover pointer, and its entry clears the stored hover. */
export const TOUCH_ENTER = 'this._isPointerOnCanvas = i.pointerType !== "touch", this._lastMouseX = i.clientX, this._lastMouseY = i.clientY, i.pointerType === "touch" && (this.currentEvent = i, this.processHoverResult(null, null)), this.requestRender()'
/** cosmos.gl's pointermove, rewritten: a finger is no hover pointer. */
export const TOUCH_MOVE = 'if (this._isPointerOnCanvas = i.pointerType !== "touch", this._lastMouseX = i.clientX, this._lastMouseY = i.clientY, this.currentEvent = i,'

const REWRITES = [
  ['  setPointImageSizes(e) {\n', SET_POINT_ACTIVITY + '  setPointImageSizes(e) {\n'],
  ['  setLinkColors(e) {\n', SET_LINK_COLORS_NOW + '  setLinkColors(e) {\n'],
  // After each drawn frame (and each empty clear) the tab moves the names with the marks.
  ['x.end(), this.device.submit();', 'x.end(), this.device.submit(), this.config.kcAfterDraw && this.config.kcAfterDraw();'],
  ['}).end(), this.device.submit()));', '}).end(), this.device.submit(), this.config.kcAfterDraw && this.config.kcAfterDraw()));'],
  // A finger, or a press that is not the primary mouse button, starts a pan far more
  // often than it taps a mark: the blocking pick waits for the click it would serve.
  ['this.updateMousePosition(i), this.findHoveredItem(!0), this.requestRender(), i.pointerType !== "mouse"', 'this.updateMousePosition(i), this._kcPickOnClick = i.pointerType !== "mouse" || i.button !== 0, this._kcPickOnClick || this.findHoveredItem(!0), this.requestRender(), i.pointerType !== "mouse"'],
  // A finger has no hover. Left as a pointer on the canvas, every few frames of a pan it
  // asks for a hover pick, whose GPU read holds the next frames until it returns (on a
  // 3x phone canvas, several frames: the marks and names stand still mid-pan). A tap
  // still picks its mark, at its click, through the blocking pick above. A finger that
  // enters drops what a mouse or pen left hovered (ring, the tab's hover state): an
  // uninterrupted tap whose pick cannot run then clicks the background, not that older
  // mark. A mouse that moves between the finger's entry and its click stores a hover
  // again, and that click goes to the mark under the mouse.
  ['this._isPointerOnCanvas = !0, this._lastMouseX = i.clientX, this._lastMouseY = i.clientY, this.requestRender()', TOUCH_ENTER],
  ['if (this._isPointerOnCanvas = !0, this._lastMouseX = i.clientX, this._lastMouseY = i.clientY, this.currentEvent = i,', TOUCH_MOVE],
  // A finger resting mid-pan fires the long press: with no context-menu handler its
  // blocking pick serves nothing.
  ['this._longPressTimerId = void 0, !this._isDestroyed && (this.findHoveredItem(!0),', 'this._longPressTimerId = void 0, !this._isDestroyed && ((this.config.onContextMenu || this.config.onPointContextMenu || this.config.onLinkContextMenu || this.config.onBackgroundContextMenu) && this.findHoveredItem(!0),'],
  ['      return;\n    }\n    (o = (n = this.config).onClick) == null', '      return;\n    }\n    this._kcPickOnClick && (this._kcPickOnClick = !1, this.findHoveredItem(!0));\n    (o = (n = this.config).onClick) == null'],
  ['  float animateStrokeWidths;\n} drawVertex;', '  float animateStrokeWidths;\n  vec4 kcClock;\n  vec4 kcCentre;\n  vec4 kcLight;\n  vec4 kcSearch;\n  float kcInk;\n} drawVertex;'],
  ['#define animateStrokeWidths drawVertex.animateStrokeWidths\n', '#define animateStrokeWidths drawVertex.animateStrokeWidths\n#define kcClock drawVertex.kcClock\n#define kcCentre drawVertex.kcCentre\n#define kcLight drawVertex.kcLight\n#define kcSearch drawVertex.kcSearch\n#define kcInk drawVertex.kcInk\n'],
  ['uniform float animateStrokeWidths;\n', 'uniform float animateStrokeWidths;\nuniform vec4 kcClock;\nuniform vec4 kcCentre;\nuniform vec4 kcLight;\nuniform vec4 kcSearch;\nuniform float kcInk;\n'],
  ['    : resolveColor(targetColor, exit);\n', '    : resolveColor(targetColor, exit);\n' + INK_GLSL + SEARCH_GLSL + ACTIVITY_GLSL],
  ['          animateStrokeWidths: "f32"\n', '          animateStrokeWidths: "f32",\n' + UNIFORM_TYPES + '\n'],
  ['          animateStrokeWidths: 0\n', '          animateStrokeWidths: 0,\n' + UNIFORM_DEFAULTS + '\n'],
  ['      animateStrokeWidths: this.shouldAnimateStrokeWidths ? 1 : 0\n', '      animateStrokeWidths: this.shouldAnimateStrokeWidths ? 1 : 0,\n' + UNIFORM_READS + '\n'],
  // The line shader: kcGrow in its block, its define and its plain uniform, then the growth.
  ['  float pixelRatio;\n} drawLine;', '  float pixelRatio;\n  vec4 kcGrow;\n} drawLine;'],
  ['#define pixelRatio drawLine.pixelRatio\n', '#define pixelRatio drawLine.pixelRatio\n#define kcGrow drawLine.kcGrow\n'],
  ['uniform float pixelRatio;\n#endif\n\nout vec4 rgbaColor;', 'uniform float pixelRatio;\nuniform vec4 kcGrow;\n#endif\n\nout vec4 rgbaColor;'],
  ['  float t = position.x;\n  float w = curvedWeight;\n', LINK_GROW_GLSL + '  float w = curvedWeight;\n'],
  ['          linkBlending: "f32",\n          pixelRatio: "f32"\n        },\n        defaultUniforms: {\n          transformationMatrix: i.transformationMatrix4x4,\n          widthScale: t.linkWidthScale,',
    '          linkBlending: "f32",\n          pixelRatio: "f32",\n          kcGrow: "vec4<f32>"\n        },\n        defaultUniforms: {\n          transformationMatrix: i.transformationMatrix4x4,\n          widthScale: t.linkWidthScale,'],
  ['          linkBlending: t.linkBlending ? 1 : 0,\n          pixelRatio: t.pixelRatio\n        }\n      },\n      drawLineFragmentUniforms',
    `          linkBlending: t.linkBlending ? 1 : 0,\n          pixelRatio: t.pixelRatio,\n          ${growRead('t', 'i')}\n        }\n      },\n      drawLineFragmentUniforms`],
  // The picking pass and the drawn pass. The memory graph sets no link handler, so its picking pass never runs.
  ['        pixelRatio: e.pixelRatio\n      },\n      drawLineFragmentUniforms: {\n        renderMode: 1,\n',
    `        pixelRatio: e.pixelRatio,\n        ${growRead('e', 'i')}\n      },\n      drawLineFragmentUniforms: {\n        renderMode: 1,\n`],
  ['        pixelRatio: e.pixelRatio\n      },\n      drawLineFragmentUniforms: {\n        renderMode: 0,\n',
    `        pixelRatio: e.pixelRatio,\n        ${growRead('e', 't')}\n      },\n      drawLineFragmentUniforms: {\n        renderMode: 0,\n`],
]

/** Refuse an upstream shader change instead of silently dropping animation. */
export function addGraphActivity(code) {
  if (code.includes(MARKER)) return code
  let out = code
  for (const [anchor, replacement] of REWRITES) {
    if (out.split(anchor).length !== 2) {
      throw new Error(`cosmos-graph-activity: the point shader or its uniforms in @cosmos.gl/graph changed (${JSON.stringify(anchor.trim().slice(0, 40))}); update scripts/cosmos-graph-activity.mjs for the new version.`)
    }
    out = out.replace(anchor, replacement)
  }
  return out
}
export function cosmosGraphActivityPlugin() {
  return {
    name: 'cosmos-graph-activity',
    enforce: 'pre',
    transform(code, id) {
      if (!/[\\/]@cosmos\.gl[\\/]graph[\\/]dist[\\/]index\.js$/.test(id.split('?')[0])) return null
      return { code: addGraphActivity(code), map: null }
    },
  }
}
