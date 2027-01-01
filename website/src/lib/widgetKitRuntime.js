/* Widget kit runtime `KC`, written into an <mcwidget> frame that opts in with a
 * `kc` root class (lib/widgetKit.ts), ahead of the fragment so its scripts can
 * call it. It reads the frame's theme vars and talks to nobody: no message to the
 * parent (the frame's own height reporter sizes it), no storage, no network.
 *
 *   KC.chart(el, spec)  Observable Plot, themed, redrawn when the width changes.
 *                       `spec` is Plot options or `(Plot, theme) => options`.
 *   KC.bind(root, fn)   calls fn(values) with the root's named controls on every
 *                       change and writes each value to its [data-out] element.
 *   [data-tooltip]      a tooltip on hover or keyboard focus.
 *   [data-tabs]         [data-tab=x] buttons show the matching [data-panel=x].
 *   [data-stepper]      [data-step] panels with [data-prev] [data-next]
 *                       [data-goto=n] [data-play]; `data-autoplay` starts playing
 *                       unless the reader prefers reduced motion.
 *   input[type=range]   the track is filled up to the value.
 */
(function () {
  'use strict'
  if (window.KC) return

  var reducedMotion = function () {
    return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)
  }
  var kitRoot = function (el) { return (el && el.closest && el.closest('.kc')) || document.querySelector('.kc') || document.body }

  // A theme colour as the browser resolves it, for Plot, which cannot read a var.
  function color(value, scope) {
    if (typeof value !== 'string' || value.indexOf('var(') < 0) return value
    var probe = document.createElement('span')
    probe.style.color = value
    kitRoot(scope).appendChild(probe)
    var out = getComputedStyle(probe).color
    probe.remove()
    return out
  }
  function palette(scope) {
    return [1, 2, 3, 4, 5, 6].map(function (i) { return color('var(--c' + i + ')', scope) })
  }

  /* ---- charts ---- */
  var charts = new WeakMap()
  function chart(el, spec) {
    if (typeof el === 'string') el = document.querySelector(el)
    if (!el) return { update: function () {}, el: null }
    var previous = charts.get(el)
    var state = {}
    var current = spec
    function draw() {
      if (!window.Plot) return
      var t = {
        width: Math.max(260, el.clientWidth || 600), palette: palette(el),
        text: color('var(--text)', el), dim: color('var(--dim)', el), line: color('var(--line)', el),
        ok: color('var(--ok)', el), warn: color('var(--warn)', el), danger: color('var(--danger)', el), accent: color('var(--accent)', el),
      }
      var o = Object.assign({}, typeof current === 'function' ? current(window.Plot, t) : current)
      o.width = o.width || t.width
      if (typeof o.style !== 'string') o.style = Object.assign({
        background: 'transparent', color: t.text, fontSize: '12px',
        fontFamily: getComputedStyle(el).fontFamily, overflow: 'visible',
      }, o.style || {})
      o.color = Object.assign({ range: t.palette }, o.color || {})
      if (o.marginLeft == null) o.marginLeft = 44
      el.replaceChildren(window.Plot.plot(o))
      el.querySelectorAll('[aria-label$="grid"] line, [aria-label$="grid"] path').forEach(function (n) {
        n.setAttribute('stroke', t.line)
        n.setAttribute('stroke-opacity', '1')
      })
      // Labels keep Plot's text colour for small-text contrast. Only default
      // ticks are dimmed; explicit axis paint and plot styles belong to the caller.
      if (typeof o.style !== 'string' && o.style.color === t.text) {
        el.querySelectorAll('[aria-label$="-axis tick"]').forEach(function (n) {
          var stroke = n.style.stroke || n.getAttribute('stroke')
          if ((!stroke || /^(currentcolor|inherit)$/i.test(stroke)) && !n.style.color) {
            if (n.style.stroke) n.style.stroke = t.dim
            else n.setAttribute('stroke', t.dim)
          }
        })
      }
    }
    draw()
    if (previous && previous.observer) previous.observer.disconnect()
    charts.set(el, state)
    function redraw() { if (charts.get(el) === state) draw() }
    var lastWidth = el.clientWidth
    state.observer = new ResizeObserver(function () {
      if (Math.abs(el.clientWidth - lastWidth) > 4) { lastWidth = el.clientWidth; redraw() }
    })
    state.observer.observe(el)
    return { update: function (next) { if (next) current = next; redraw() }, el: el }
  }

  /* ---- tooltips ---- */
  var tip = null
  var tipTarget = null
  var tipId = 0
  function hideTip() {
    if (!tip || !tipTarget) return
    var ids = (tipTarget.getAttribute('aria-describedby') || '').split(/\s+/).filter(function (id) { return id && id !== tip.id })
    if (ids.length) tipTarget.setAttribute('aria-describedby', ids.join(' '))
    else tipTarget.removeAttribute('aria-describedby')
    tip.hidden = true
    tip.classList.remove('on')
    tipTarget = null
  }
  function tooltipTarget(e) {
    var target = e.target.closest && e.target.closest('[data-tooltip]')
    return target && target.closest('.kc') ? target : null
  }
  function showTip(e) {
    var target = tooltipTarget(e)
    if (!target) return
    hideTip()
    if (!tip) {
      tip = document.createElement('div')
      tip.className = 'kc-tip'
      tip.setAttribute('role', 'tooltip')
      do { tip.id = 'kc-tooltip-' + (++tipId) } while (document.getElementById(tip.id))
    }
    target.closest('.kc').appendChild(tip)
    tipTarget = target
    tip.textContent = target.getAttribute('data-tooltip')
    tip.hidden = false
    target.setAttribute('aria-describedby', [target.getAttribute('aria-describedby'), tip.id].filter(Boolean).join(' '))
    var r = target.getBoundingClientRect()
    var w = tip.offsetWidth
    tip.style.left = Math.max(6, Math.min(innerWidth - w - 6, r.left + r.width / 2 - w / 2)) + 'px'
    tip.style.top = Math.max(6, r.top - tip.offsetHeight - 8) + 'px'
    tip.classList.add('on')
  }
  document.addEventListener('pointerover', showTip)
  document.addEventListener('focusin', showTip)
  document.addEventListener('pointerout', function (e) {
    if (tooltipTarget(e) === tipTarget && !(tipTarget && tipTarget.contains(document.activeElement))) hideTip()
  })
  document.addEventListener('focusout', function (e) { if (tooltipTarget(e) === tipTarget) hideTip() })
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') hideTip() })

  /* ---- tabs ---- */
  function selectTab(root, key) {
    root.querySelectorAll('[data-tab]').forEach(function (b) {
      if (b.closest('[data-tabs]') !== root) return
      var on = b.getAttribute('data-tab') === key
      b.setAttribute('aria-selected', String(on))
      b.classList.toggle('active', on)
    })
    root.querySelectorAll('[data-panel]').forEach(function (p) {
      if (p.closest('[data-tabs]') === root) p.hidden = p.getAttribute('data-panel') !== key
    })
    root.dispatchEvent(new CustomEvent('kc:tab', { detail: key, bubbles: true }))
  }
  function tabs(root) {
    var buttons = Array.prototype.filter.call(root.querySelectorAll('[data-tab]'), function (b) { return b.closest('[data-tabs]') === root })
    var first = buttons[0]
    if (!first) return
    root.addEventListener('click', function (e) {
      var b = e.target.closest('[data-tab]')
      if (b && b.closest('[data-tabs]') === root) selectTab(root, b.getAttribute('data-tab'))
    })
    selectTab(root, (buttons.find(function (b) { return b.getAttribute('aria-selected') === 'true' }) || first).getAttribute('data-tab'))
  }

  /* ---- stepper ---- */
  function stepper(root) {
    var steps = Array.prototype.filter.call(root.querySelectorAll('[data-step]'), function (s) { return s.closest('[data-stepper]') === root })
    var own = function (selector) {
      return Array.prototype.filter.call(root.querySelectorAll(selector), function (n) { return n.closest('[data-stepper]') === root })
    }
    if (!steps.length) {
      own('[data-step-label]').forEach(function (l) { l.textContent = '' })
      own('[data-prev], [data-next], [data-goto], [data-play]').forEach(function (b) { b.disabled = true })
      own('[data-play]').forEach(function (b) { b.setAttribute('aria-pressed', 'false') })
      return
    }
    var i = 0
    var timer = null
    var dots = own('.dots')[0]
    if (dots && !dots.children.length) steps.forEach(function () { dots.appendChild(document.createElement('i')) })
    function go(n) {
      i = Math.max(0, Math.min(steps.length - 1, n))
      steps.forEach(function (s, k) { s.hidden = k !== i })
      own('[data-prev]').forEach(function (b) { b.disabled = i === 0 })
      own('[data-next]').forEach(function (b) { b.disabled = i === steps.length - 1 })
      own('[data-goto]').forEach(function (b) {
        var on = +b.getAttribute('data-goto') === i
        b.classList.toggle('active', on)
        b.setAttribute('aria-selected', String(on))
      })
      own('[data-step-label]').forEach(function (l) { l.textContent = (i + 1) + ' / ' + steps.length })
      if (dots) Array.prototype.forEach.call(dots.children, function (d, k) { d.classList.toggle('on', k === i) })
      root.dispatchEvent(new CustomEvent('kc:step', { detail: { index: i, step: steps[i] }, bubbles: true }))
    }
    function play(on) {
      clearInterval(timer)
      timer = null
      own('[data-play]').forEach(function (b) {
        b.setAttribute('aria-pressed', String(!!on))
        // The fragment names both labels; the runtime has no copy of its own.
        var label = b.querySelector('[data-play-label]')
        var text = b.getAttribute(on ? 'data-pause-text' : 'data-play-text')
        if (label && text) label.textContent = text
      })
      if (!on) return
      if (i >= steps.length - 1) go(0)
      timer = setInterval(function () {
        if (i >= steps.length - 1) { play(false); return }
        go(i + 1)
      }, +(root.getAttribute('data-interval') || 2600))
    }
    root.addEventListener('click', function (e) {
      var b = e.target.closest('button')
      if (!b || b.closest('[data-stepper]') !== root) return
      if (b.hasAttribute('data-prev')) { play(false); go(i - 1) }
      else if (b.hasAttribute('data-next')) { play(false); go(i + 1) }
      else if (b.hasAttribute('data-goto')) { play(false); go(+b.getAttribute('data-goto')) }
      else if (b.hasAttribute('data-play')) play(!timer)
    })
    go(0)
    if (root.hasAttribute('data-autoplay') && !reducedMotion()) play(true)
  }

  /* ---- controls ---- */
  function fillRange(r) {
    if (!r.closest('.kc')) return
    var min = r.min === '' ? 0 : +r.min
    var max = r.max === '' ? 100 : +r.max
    r.style.setProperty('--fill', ((+r.value - min) / ((max - min) || 1) * 100) + '%')
  }
  document.addEventListener('input', function (e) { if (e.target.type === 'range') fillRange(e.target) })

  function bind(root, fn) {
    if (typeof root === 'string') root = document.querySelector(root)
    root = root || document
    var fields = root.querySelectorAll('input[name], select[name], textarea[name]')
    function values() {
      var v = {}
      fields.forEach(function (f) {
        if (f.type === 'radio') {
          // An unselected radio group has no key in values; its outputs stay empty.
          if (f.checked) v[f.name] = f.value
        } else if (f.tagName === 'SELECT' && f.multiple) {
          v[f.name] = Array.from(f.selectedOptions, function (o) { return o.value })
        } else v[f.name] = f.type === 'checkbox' ? f.checked : (f.type === 'range' || f.type === 'number') ? +f.value : f.value
      })
      return v
    }
    function run() {
      var v = values()
      root.querySelectorAll('[data-out]').forEach(function (o) {
        var x = v[o.getAttribute('data-out')]
        var fmt = o.getAttribute('data-format')
        o.textContent = x == null ? '' : fmt === 'int' ? Math.round(x).toLocaleString() : fmt && fmt.indexOf('{}') >= 0 ? fmt.replace('{}', x) : x
      })
      if (fn) fn(v)
    }
    fields.forEach(function (f) {
      if (f.type === 'range') fillRange(f)
      var event = f.tagName === 'SELECT' || f.type === 'checkbox' || f.type === 'radio' ? 'change' : 'input'
      f.addEventListener(event, run)
    })
    var forms = new Set(Array.from(fields, function (f) { return f.form }).filter(Boolean))
    forms.forEach(function (form) {
      form.addEventListener('reset', function (e) {
        // A task runs after native reset defaults, unlike a microtask checkpoint.
        setTimeout(function () {
          if (e.defaultPrevented) return
          fields.forEach(function (f) { if (f.type === 'range') fillRange(f) })
          run()
        }, 0)
      })
    })
    run()
    return { values: values, run: run }
  }

  function init() {
    document.querySelectorAll('.kc input[type="range"]').forEach(fillRange)
    document.querySelectorAll('.kc[data-tabs], .kc [data-tabs]').forEach(tabs)
    document.querySelectorAll('.kc[data-stepper], .kc [data-stepper]').forEach(stepper)
  }
  window.KC = { chart: chart, bind: bind, palette: palette, color: color }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init)
  else init()
})()
