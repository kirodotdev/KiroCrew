/**
 * Point-only activation: arrival and packed hold are uploaded once per recall.
 * The clock uniforms drive the strike, brightness flickers and shared afterglow.
 * shortcut: the dev pre-bundle omits this transform; verify with a built preview
 * until Vite's pre-bundle supports the same hook.
 */
const MARKER = '// kiro-crew: graph activity'
const UNIFORM_TYPES = '          kcClock: "vec4<f32>",\n          kcCentre: "vec4<f32>",\n          kcLight: "vec4<f32>"'
const UNIFORM_DEFAULTS = '          kcClock: [0, 0, 0, 0],\n          kcCentre: [0, 0, 0, 0],\n          kcLight: [0, 0, 0, 0]'
const UNIFORM_READS = '      kcClock: t.kcActivity ? t.kcActivity.clock : [0, 0, 0, 0],\n      kcCentre: t.kcActivity ? t.kcActivity.centre : [0, 0, 0, 0],\n      kcLight: t.kcActivity ? t.kcActivity.light : [0, 0, 0, 0]'

export const ACTIVITY_GLSL = `
  ${MARKER}
  if (imageIndex >= 0.0 && kcLight.z > 0.0) {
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
    if (high - low < 0.01) lit = pointColor.rgb;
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
    pointColor.rgb = mix(pointColor.rgb, flashLit, min(1.0, flash) * kcLight.w);
    pointColor.a = mix(pointColor.a, 1.0, min(1.0, flash * 0.45));
    float sizeFlash = flashAge >= 60.0 ? tail : flash;
    pointSize *= 1.0 + kcCentre.z * kcA + 0.36 * sizeFlash;
  }
`

/** The upload the activity runner calls once per recall, added to cosmos.gl's Graph. */
export const SET_POINT_ACTIVITY = `  setPointActivity(at, strength) {
    if (this._isDestroyed || !this.points) return;
    if (this.graph.pointsNumber !== at.length) {
      // New positions are staged for the next render: stage these with them, as the
      // stock setters do, so one render commits all three at the new count.
      this.graph.inputPointImageIndices = at;
      this.graph.inputPointImageSizes = strength;
      this.isPointImageIndicesUpdateNeeded = !0;
      this.isPointImageSizesUpdateNeeded = !0;
      return;
    }
    this.graph.inputPointImageIndices = this.graph.pointImageIndices = at;
    this.graph.inputPointImageSizes = this.graph.pointImageSizes = strength;
    this.points.updateImageIndices();
    this.points.updateImageSizes();
    this.requestRender();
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
  ['  float animateStrokeWidths;\n} drawVertex;', '  float animateStrokeWidths;\n  vec4 kcClock;\n  vec4 kcCentre;\n  vec4 kcLight;\n} drawVertex;'],
  ['#define animateStrokeWidths drawVertex.animateStrokeWidths\n', '#define animateStrokeWidths drawVertex.animateStrokeWidths\n#define kcClock drawVertex.kcClock\n#define kcCentre drawVertex.kcCentre\n#define kcLight drawVertex.kcLight\n'],
  ['uniform float animateStrokeWidths;\n', 'uniform float animateStrokeWidths;\nuniform vec4 kcClock;\nuniform vec4 kcCentre;\nuniform vec4 kcLight;\n'],
  ['    : resolveColor(targetColor, exit);\n', '    : resolveColor(targetColor, exit);\n' + ACTIVITY_GLSL],
  ['          animateStrokeWidths: "f32"\n', '          animateStrokeWidths: "f32",\n' + UNIFORM_TYPES + '\n'],
  ['          animateStrokeWidths: 0\n', '          animateStrokeWidths: 0,\n' + UNIFORM_DEFAULTS + '\n'],
  ['      animateStrokeWidths: this.shouldAnimateStrokeWidths ? 1 : 0\n', '      animateStrokeWidths: this.shouldAnimateStrokeWidths ? 1 : 0,\n' + UNIFORM_READS + '\n'],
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
