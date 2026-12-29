/**
 * The orb's frames for the desktop agent panel's screenshot harness
 * (`capture-53569-desktop-agent.mjs`, which shoots them after its own panel
 * frames, in light and dark, and takes `DA_SCENES` names from here too).
 *
 * - The icon with nobody there: at rest, at work, paused, with an approval
 *   waiting, done and not done. Each is 36 by 36 with no words, its mark whole
 *   inside the circle.
 * - The working row under a hover: Stop, the step and the chevron, and no
 *   Pause: the row holds Stop and the orb.
 * - The same row with keys alone: Tab and Shift+Tab walk Stop and the orb,
 *   and it stays across the desktop app's wrap at either end.
 * - Sending: the words on their way beside Stop, in full until the send is
 *   answered, the surface no wider than they are. Stopping: the spinner in
 *   Stop's place and the word Stopping, the stop not answered yet.
 * - Paused with a step short enough for the face's line beside Stop's word
 *   and Resume, which leave the words 110 pt of the 340: `Paused · Open TV`,
 *   the step whole and the words no wider than they are.
 * - Done with no reply: the check, Done and the chevron. Not done with a
 *   reply that says why: the reason in full, on up to three lines. Done with
 *   a voice that failed since: the error is the face's error line under its
 *   words, an ErrorNotice.
 * - Voice failed: the short word, Retry and Type instead; the error is the
 *   error line under them, whatever it says.
 * - An approval in its first 0.5 s: Allow takes no press yet, nothing holds
 *   the focus, and Allow lands well clear of Stop, which shows its word on
 *   the card's head row.
 * - The security rule's two scopes, shown under its buttons in the card's
 *   own flow: the window grows to hold them, the command stays in view and
 *   each scope reads in full inside the window.
 * - The compact question card of three questions: the first page with
 *   Stop and its word, Previous, the page and Next; the second, a question
 *   of several answers with their boxes; the last, with what is still
 *   unanswered and Submit. And an answer near its limit. A question of 500
 *   characters: the head row keeps Stop and no words, the question scrolls
 *   in its own 96 pt box over the choices, its foot fading while more lies
 *   below and its top at its end, and Submit and Dismiss stay pinned in
 *   view under the body.
 * - An approval whose request is longer than the card's room: at its top,
 *   the foot fading over Deny, which stays in view under the scroll, and
 *   scrolled to its end, with Allow in view too; and
 *   one whose window moved at the same size, where a
 *   press on Allow is refused and Allow keeps its look: it does not dim again.
 * - A failed Allow in Spanish, whose error runs past two lines under the
 *   card: it shows two, its whole text is its tooltip, and the request,
 *   Deny and Allow stay in view.
 * - A run's rows in a hands-free session. The run's face
 *   while it works and no words are kept (Stop as the circle, the level
 *   bars and Stop listening, the two stops told apart by name, tone, glyph,
 *   shape and place); words kept on the run's face (Send what you said, in
 *   a full-width row under the run's); a paused run's face (Stop, Resume and
 *   the orb, with Stop listening in the voice's row and no level bars);
 *   and words kept on the opened run, in the row under its head, which
 *   keeps Pause.
 * - Words kept on the listening face under reduced motion: Not sent shows
 *   as words over Send, with the time left in place of the line.
 * - The slot after a run that ended with no step: nothing while the
 *   microphone is blocked or voice is off (the notes line says each), and
 *   the listening-stopped glyph, set by a fixture.
 * - An opened run with more steps than its window holds, and a reply longer
 *   than its three lines: each shows its newest line and fades its top,
 *   where its start is hidden.
 * - The panel's Permissions card after a refused ask (Open System Settings
 *   and its line), and with a grant that waits for a restart (Allowed,
 *   Restart Kiro Crew and what a restart costs).
 * - The typing face a summons shows after a run that ended while the person
 *   had it open: the ending is read, so the field takes the keys with New
 *   beside it, and the menu bar item was never told of an unread ending.
 *
 * Where the orb holds the keyboard focus (the Tab order), the focus is the surface's edge in accent,
 * 2 pt wide and at least 3:1 against the surface, with no circle round the
 * orb on its state ring.
 *
 * Each scene is the harness's shape: `act` drives the page, `check` asserts
 * what the name says. A `moment` scene is read and shot as soon as the
 * surface settles (with `at`, that many ms after `face` comes into view), and
 * `check` gets what `moment` read. `keepPointer` leaves the pointer where
 * `act` put it for the shot.
 *
 * `kit` is the harness's own fixtures and helpers, so this file holds only
 * the scenes.
 */

import { holdClock } from './desktop-agent-frame-probe.mjs'
import { KEPT_WORDS, keptRow, sessionRuns, sessionRunsDone } from './desktop-agent-voice-scenes.mjs'

/** Where every live face keeps Stop: column B, 6 pt down, 24 pt tall. On a
 *  run's row its word makes it wider than tall. */
const STOP_AT = { x: 40, y: 6, height: 24 }
/** The least room between Stop and a button that commits an answer on the
 *  row below it. Stop with its word on an approval's head row ends 72 pt
 *  short of Allow on the 248 pt card. */
const CLEAR_OF_STOP = 64
/** The custom answer's limit on an `ask_question` card, and how much of it
 *  the near-limit frame types. */
const ASK_ANSWER_LIMIT = 1482
const NEAR_LIMIT = ASK_ANSWER_LIMIT - 12
/** What a fast run says when it leaves its last step to the person: five lines on the row. */
const LEFT_STEP = 'I filled in the form for you, but I did not press Send, because that sends the message to everyone on the list. Look it over, then press Send in Notes.'

/** *testId*'s box relative to the panel's frame, which is the window. */
async function boxIn(page, testId) {
  const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
  const box = await page.getByTestId(testId).first().boundingBox()
  return box && { x: box.x - frame.x, y: box.y - frame.y, width: box.width, height: box.height }
}


/** The paused face's words are as wide as what they show: the step whole on
 *  Paused's line, or left out, and no room after them before the chevron. */
export function pausedWordsFit(page) {
  return page.getByTestId('desktop-agent-chip-word').evaluate(el => {
    const box = el.getBoundingClientRect()
    const words = document.createRange()
    words.selectNodeContents(el)
    const step = el.querySelector('[data-testid="desktop-agent-paused-step"]')?.getBoundingClientRect()
    const whole = !step || (step.top < box.top + box.height / 2 && step.right <= box.right + 0.5)
    return whole && box.right - words.getBoundingClientRect().right < 1
  })
}

/** How long a key stays down: a person's press is tens of ms. */
const KEY_HELD_MS = 40
/** How long a key's focus and the face's change take to settle. */
const KEY_SETTLE_MS = 600

/** *key* (`Tab` or `Shift+Tab`) pressed and held as a person does, then
 *  given time to settle. */
async function pressLikeAPerson(page, key) {
  const shift = key.startsWith('Shift+')
  if (shift) await page.keyboard.down('Shift')
  await page.keyboard.down('Tab')
  await page.waitForTimeout(KEY_HELD_MS)
  await page.keyboard.up('Tab')
  if (shift) await page.keyboard.up('Shift')
  await page.waitForTimeout(KEY_SETTLE_MS)
}

/** The desktop app's wrap at either end of the Tab order, which a headless
 *  browser does not do: a Tab past the last stop, or a Shift+Tab before the
 *  first, takes the focus out of the page, and Electron's `TakeFocus` brings
 *  it back to the first stop or the last in a later task (3 to 4 ms after the
 *  key went down, on a Mac). */
function wrapLikeTheShell(page) {
  return page.evaluate(() => {
    addEventListener('keydown', e => {
      if (e.key !== 'Tab') return
      const back = e.shiftKey
      setTimeout(() => {
        if (document.activeElement !== document.body) return
        setTimeout(() => {
          const stops = [...document.querySelectorAll('button:not([disabled])')].filter(b => !b.closest('[inert]') && b.getBoundingClientRect().width > 0)
          const to = back ? stops.at(-1) : stops[0]
          to?.focus()
        }, 3)
      }, 0)
    }, true)
  })
}

/** The orb *testId* holds the keyboard focus, drawn on the surface's edge:
 *  the accent, 2 pt wide, at least 3:1 against the surface, and no outline
 *  of the orb's own, which would ring its state ring. */
async function orbFocusOnEdge(page, assert, testId) {
  const got = await page.getByTestId(testId).evaluate(orb => {
    const surface = orb.closest('[data-desktop-agent-surface]')
    const edge = surface.querySelector(':scope > [data-desktop-agent-edge]')
    const probe = document.createElement('span')
    probe.style.color = 'var(--accent)'
    surface.append(probe)
    const accent = getComputedStyle(probe).color
    probe.remove()
    const lum = color => {
      const [r, g, b] = color.slice(color.indexOf('(') + 1, color.indexOf(')')).split(',').slice(0, 3).map(Number).map(c => {
        const v = c / 255
        return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
      })
      return 0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    const style = getComputedStyle(edge)
    const [a, b] = [lum(style.borderTopColor), lum(getComputedStyle(surface).backgroundColor)]
    return {
      focused: orb === document.activeElement && orb.matches(':focus-visible'),
      outline: getComputedStyle(orb).outlineStyle,
      width: style.borderTopWidth,
      accent: style.borderTopColor === accent,
      halo: style.boxShadow,
      contrast: Math.round(((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)) * 100) / 100,
    }
  })
  assert(`${testId} holds the keyboard focus, drawn on the surface's edge in accent, 2 pt, no ring round the orb`,
    got.focused && got.outline === 'none' && got.width === '2px' && got.accent && got.halo === 'none' && got.contrast >= 3, JSON.stringify(got))
  return got
}

export function orbScenes(kit) {
  const { assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, CLICKING, CLICKED, TYPE_CARD, OVERRIDE_ROWS, QUESTION, SLOT, onSlot } = kit
  const { panelOf, viewIs, ghostMoodOf, listen, sttOpened, speechPosts, endRun, REFUSED_ROWS, said, call, assertDangerStop, stepSaid } = kit
  const ringOf = page => page.getByTestId('desktop-agent-ring').getAttribute('data-ring')
  const frameWidth = async page => Math.ceil((await page.getByTestId('desktop-agent-frame').boundingBox()).width)
  const runRows = [REQUEST, LAUNCHED, READ, CLICKING]
  /** An approval whose request runs far past the card's room. */
  const LONG_NOTE = 'Milk, eggs, bread, butter, apples, rice, coffee, tea, flour and sugar for the week. '.repeat(9).trim()
  const LONG_TYPE_CARD = {
    ...TYPE_CARD,
    content: `Tool: Type text in Notes: ${LONG_NOTE}`,
    meta: { ...TYPE_CARD.meta, approval_id: 'ap-5', mid: 'mid-ap-5', input: { app: 'Notes', text: LONG_NOTE } },
  }
  /** A cloud command that cannot be undone, and the reason the gateway sends. */
  const RISKY = 'aws s3 rb s3://photos-2019 --force'
  const RISKY_WHY = 'rm deletes objects (all under a prefix with --recursive) and rb deletes the bucket (and every object with --force); unversioned data cannot be recovered.'
  /** A shell call, and the agent's own words for it. */
  const TIDY = 'mkdir -p 2019 && mv IMG_*.jpg 2019/'
  const TIDY_WHY = 'Put the photos from 2019 in their own folder'
  /** Why the gateway holds a sub-agent's start (`BackendGuardHold`). */
  const SPAWN_WHY = 'photo-helper\'s file limits don\'t apply on Kiro CLI. Approving lets only this sub-agent run go ahead without them; the next one asks again.'
  /** The approvals the moved card's scene sent. */
  let approvalsSent = 0

  /** The icon alone in the window, with *mark* or none at its lower right, whole inside its circle. */
  async function iconAlone(page, mark = null) {
    const got = await page.evaluate(() => {
      const box = el => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height } }
      const badge = document.querySelector('[data-testid="desktop-agent-icon-mark"]')
      const face = document.querySelector('[data-desktop-agent-face]')
      return { view: document.querySelector('[data-testid="desktop-agent-panel"]').dataset.view, frame: box(document.querySelector('[data-testid="desktop-agent-frame"]')), words: face.innerText.trim(), mark: badge?.dataset.mark ?? null, badge: badge && box(badge) }
    })
    assert('the icon alone, 36 by 36, with no words', got.view === 'orb' && Math.ceil(got.frame.width) === 36 && Math.ceil(got.frame.height) === 36 && got.words === '', JSON.stringify(got))
    assert(`its mark is ${mark}`, got.mark === mark, String(got.mark))
    if (got.badge) {
      const far = Math.hypot(got.badge.x + got.badge.width / 2 - got.frame.x - 18, got.badge.y + got.badge.height / 2 - got.frame.y - 18) + got.badge.width / 2
      assert('the mark whole inside the circle', far <= 18, String(far))
    }
  }
  async function stopInItsSlot(page) {
    const stop = await boxIn(page, 'desktop-agent-stop')
    assert('Stop in column B', stop && ['x', 'y', 'height'].every(k => Math.abs(stop[k] - STOP_AT[k]) < 0.5) && stop.width >= 24, JSON.stringify(stop))
    return stop
  }
  /** The run's Stop in *within* says Stop, its name and its tooltip too. */
  async function stopSaysStop(within) {
    const stop = within.getByTestId('desktop-agent-stop')
    const got = { word: (await stop.innerText()).trim(), name: await stop.getAttribute('aria-label'), tip: await stop.getAttribute('title') }
    assert('Stop says its word, its name and its tooltip the same', got.word === 'Stop' && got.name === 'Stop' && got.tip === 'Stop', JSON.stringify(got))
  }
  /** A card's head row holds the run's Stop with its word. */
  async function namedStopOn(page, testId) {
    const word = page.getByTestId(testId).getByTestId('desktop-agent-stop-word')
    assert('Stop with its word on the card\'s head row', (await word.count()) === 1 && (await word.innerText()).trim() === 'Stop')
  }
  /** A grant's row on the panel's card reads clear: its name ends before its
   *  tip, nothing of its action overlaps the name, and both sit inside the row. */
  async function grantRowReadsClear(page, grant) {
    const got = await page.getByTestId('desktop-agent-island').getByTestId(`permissions-row-${grant}`).evaluate(row => {
      const name = row.firstElementChild
      const [n, label, tip, action, box] = [name, name.firstElementChild, name.lastElementChild, row.lastElementChild, row].map(el => el.getBoundingClientRect())
      const apart = n.right <= action.left + 0.5 || n.bottom <= action.top + 0.5
      const inside = [n, action].every(b => b.top >= box.top - 0.5 && b.bottom <= box.bottom + 0.5 && b.right <= box.right + 0.5)
      return { name: label.right <= tip.left + 0.5, apart, inside }
    })
    assert(`the ${grant} row reads clear`, got.name && got.apart && got.inside, JSON.stringify(got))
  }
  /** The panel's Permissions card, all of it inside the island. */
  async function wholePermissionsCard(page) {
    const island = await page.getByTestId('desktop-agent-island').boundingBox()
    const card = await page.getByTestId('desktop-agent-island').getByTestId('permissions-card').boundingBox()
    assert('the whole card shows', card && card.x >= island.x - 0.5 && card.y >= island.y - 0.5 && card.x + card.width <= island.x + island.width + 0.5 && card.y + card.height <= island.y + island.height + 0.5, JSON.stringify({ island, card }))
  }
  /** The question waiting as the panel opens (the scene's `questions`),
   *  shown as the panel's compact card. */
  async function showCard(page, text) {
    await page.getByTestId('compact-question-card').getByText(text).last().waitFor({ timeout: 10_000 })
  }

  const PAGES = {
    slot: SLOT, ask_id: 'ask-3',
    questions: [
      QUESTION.questions[0],
      {
        question: 'Which lists should I add it to?', header: 'Lists', multiSelect: true,
        options: [{ label: 'Groceries' }, { label: 'Weekend list' }, { label: 'Pantry' }],
      },
      { question: 'Should it go at the top?', header: 'Place', options: [{ label: 'At the top' }, { label: 'At the end' }] },
    ],
  }
  /** The card's page *n* of three, reached by Next question. */
  async function toPage(page, n, text) {
    for (let i = 1; i < n; i += 1) await card(page).getByRole('button', { name: 'Next question' }).click()
    await card(page).getByText(text).last().waitFor({ timeout: 5_000 })
  }
  /** The card's head names page *n* of three, with Previous and Next. */
  async function pagedAt(page, n) {
    const head = card(page).getByTestId('compact-question-head')
    assert(`the page in the head: ${n}/3`, (await head.innerText()).includes(`${n}/3`), await head.innerText())
    assert('Previous only after the first page', (await head.getByRole('button', { name: 'Previous question' }).isDisabled()) === (n === 1))
    assert('Next until the last page', (await head.getByRole('button', { name: 'Next question' }).isDisabled()) === (n === 3))
  }
  const card = page => page.getByTestId('compact-question-card')
  /** A question of 500 characters, taller than the room the panel has. */
  const LONG = {
    slot: SLOT, ask_id: 'ask-4',
    questions: [{
      question: '買い物メモに牛乳を足す前に、どのリストを今のまま残すか教えてください。'.repeat(20).slice(0, 500),
      header: '確認',
      options: [{ label: '今のまま残す' }, { label: '書き換える' }],
    }],
  }
  const LONG_START = LONG.questions[0].question.slice(0, 12)
  /** *testId* is in the card's pinned answer row, not its scrolling body,
   *  every pixel of it inside the window, and the control itself under its
   *  middle. */
  async function pinnedInView(page, testId) {
    const got = await page.getByTestId(testId).evaluate(el => {
      const r = el.getBoundingClientRect()
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
      return {
        pinned: Boolean(el.closest('[data-testid="compact-question-answers"]')) && !el.closest('[data-testid="compact-question-body"]'),
        window: r.top >= -0.5 && r.left >= -0.5 && r.bottom <= innerHeight + 0.5 && r.right <= innerWidth + 0.5,
        hit: Boolean(hit && el.contains(hit)),
      }
    })
    assert(`${testId} pinned, in view and takes the press`, got.pinned && got.window && got.hit, JSON.stringify(got))
  }
  /** The question's own box: whether it scrolls, where, and which way its
   *  cue says more of it lies. */
  const questionBox = page => card(page).getByTestId('compact-question-text').evaluate(el => ({
    height: el.getBoundingClientRect().height,
    scrolls: el.scrollHeight > el.clientHeight + 1,
    top: el.scrollTop,
    below: el.hasAttribute('data-more-below'),
    above: el.hasAttribute('data-more-above'),
  }))
  /** The head row holds Stop and no words: one fixed row, the question in the body. */
  async function fixedHead(page) {
    const head = card(page).getByTestId('compact-question-head')
    const box = await head.boundingBox()
    assert('the head row is one fixed row', box && box.height <= 36.5, JSON.stringify(box))
    const words = (await head.innerText()).split('\n').map(w => w.trim()).filter(Boolean).join(' / ')
    assert('Stop and what the card is in the head row, no word of the question', words === 'Stop / Has a question', words)
    assert('the question in the body', (await card(page).getByTestId('compact-question-body').getByText(LONG_START).count()) === 1)
  }
  /** The card held still for `ARM_MS` since its last change (a pick, a page):
   *  its Submit takes a press. */
  const armed = page => page.locator('[data-testid="compact-question-card"][data-armed="true"]').waitFor({ timeout: 5_000 })
  /** The controls of the run's row *testId*, in order, by test id. */
  const rowControls = (page, testId) => page.getByTestId(testId).first().evaluate(row => [...row.querySelectorAll('button')].map(b => b.dataset.testid).join())
  const sessionRun = sessionRuns(kit)
  /** *testId*'s scroll box: whether it scrolls, shows its end, and which
   *  way its cue says more of it lies. */
  async function scrollCue(page, testId) {
    return page.getByTestId(testId).evaluate(el => ({
      scrolls: el.scrollHeight > el.clientHeight + 1,
      atEnd: el.scrollHeight - el.clientHeight - el.scrollTop <= 1,
      above: el.hasAttribute('data-more-above'),
      below: el.hasAttribute('data-more-below'),
    }))
  }
  /** Opens the run from its face and waits for its steps. */
  async function openRun(page) {
    await page.getByTestId('desktop-agent-mark').click()
    await viewIs(page, 'island')
    await page.getByTestId('desktop-agent-step').first().waitFor({ timeout: 10_000 })
  }
  /** Fourteen steps across seven apps, no two in a row alike: more than the
   *  opened run's window holds. */
  const LONG_RUN = ['Notes', 'Reminders', 'Calendar', 'Mail', 'Safari', 'Finder', 'Messages'].flatMap((app, i) => [
    call(`f${i}a`, 'computer_launch_app', { app }, true),
    call(`f${i}b`, 'computer_get_state', { app }, true),
  ])
  const LONG_REPLY = [
    'I added **milk** to your Groceries note, under the eggs.',
    ' The note already had bread, butter and coffee, so milk now sits after the eggs with the rest of the dairy.',
    ' Your Reminders list has a milk reminder for Friday too; I left it as it was.',
  ]

  /** Words with no name and no question before them: kept for a press. */
  const keptInFull = async page => { const got = await keptRow(page); assert('the kept words read in full, in a row across the face', got.whole && got.lines <= 2 && got.across, JSON.stringify(got)) }
  function keepWords(ctl) {
    ctl.hear('final', { text: KEPT_WORDS })
    ctl.hear('endpoint', { complete: true })
  }

  return [
    {
      // Nothing runs and nobody is there: the panel rests as the icon.
      name: 'panel-rest',
      state: agentState(),
      input: 'typing',
      unattended: true,
      view0: 'orb',
      check: async page => {
        const orb = page.getByTestId('desktop-agent-orb')
        assert('the orb is named Ask Kiro Crew', (await orb.getAttribute('aria-label')) === 'Ask Kiro Crew')
        assert('the idle ghost', (await ghostMoodOf(page)) === 'idle')
        assert('no ring at rest', (await page.getByTestId('desktop-agent-ring').count()) === 0)
        const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
        assert('the orb alone, 36 by 36', Math.ceil(frame.width) === 36 && Math.ceil(frame.height) === 36, JSON.stringify(frame))
      },
    },
    {
      // The same orb with the pointer over it: its edge turns accent, and the
      // button that hides the panel comes in beside the ghost, which stays.
      name: 'panel-rest-hover',
      state: agentState(),
      input: 'typing',
      unattended: true,
      view0: 'orb',
      keepPointer: true,
      act: async page => {
        await page.mouse.move(18, 18)
        await page.locator('[data-testid="desktop-agent-rest"][data-revealed="true"]').waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const seen = await page.locator('[data-desktop-agent-edge]').first().evaluate(edge => {
          const probe = document.createElement('span')
          probe.style.color = 'var(--accent)'
          document.body.append(probe)
          const accent = getComputedStyle(probe).color
          probe.remove()
          return { edge: getComputedStyle(edge).borderTopColor, accent }
        })
        assert('the edge is accent', seen.edge === seen.accent, JSON.stringify(seen))
        const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
        const cross = await boxIn(page, 'desktop-agent-hide')
        const orb = await boxIn(page, 'desktop-agent-orb')
        assert('the ghost stays', orb.x === 0 && orb.y === 0 && orb.width === 36, JSON.stringify(orb))
        assert('the button in the slot, whole inside the window', cross.x === STOP_AT.x && cross.y === STOP_AT.y && cross.width === 24 && cross.height === STOP_AT.height && Math.ceil(frame.width) === 70 && Math.ceil(frame.height) === 36, JSON.stringify({ cross, frame }))
        assert('it is named for what it does', (await page.getByTestId('desktop-agent-hide').getAttribute('aria-label')) === 'Hide Ask Kiro Crew')
      },
      after: async page => {
        // From the ghost onto the button, across the face: it stays; off the
        // panel it goes, and the window is the orb's again.
        await page.mouse.move(52, 18, { steps: 6 })
        await page.waitForTimeout(700)
        assert('it stays under the pointer', (await page.getByTestId('desktop-agent-rest').getAttribute('data-revealed')) === 'true')
        await page.mouse.move(300, 300)
        await page.waitForFunction(() => window.__desktopAgentFixture.sizes.at(-1).width === 36, null, { timeout: 5_000 })
        await page.mouse.move(18, 18)
        await page.locator('[data-testid="desktop-agent-rest"][data-revealed="true"]').waitFor({ timeout: 5_000 })
        await page.locator('[data-desktop-agent-surface][data-morphing="false"]').waitFor({ timeout: 5_000 })
        await page.mouse.click(52, 18)
        assert('a press hides the panel, and opens nothing', (await page.evaluate(() => window.__desktopAgentFixture.hidden)) === 1 && (await panelOf(page).getAttribute('data-view')) === 'orb')
      },
    },
    // The icon in each state, with nobody there.
    ...[
      { name: 'panel-icon-working', ring: 'working', mark: null },
      { name: 'panel-icon-paused', next: { state: 'paused', reason: 'takeover', target_app: 'Notes' }, ring: 'paused', mark: 'paused' },
      { name: 'panel-icon-approval', card: true, ring: 'attention', mark: 'needs' },
      { name: 'panel-icon-done', rows: [REQUEST, LAUNCHED, READ, CLICKED], next: { state: 'idle', reason: 'done' }, ending: 'done', ring: 'done', mark: 'done' },
      { name: 'panel-icon-not-done', rows: REFUSED_ROWS, next: { state: 'idle' }, ending: 'not-done', ring: 'notdone', mark: 'notdone' },
      // A fast run that left a step to the person: a waiting card's icon. Pointed at, it says all of the step.
      { name: 'panel-icon-needs-you', rows: [REQUEST, LAUNCHED, READ, { ...said(LEFT_STEP), meta: { ending: 'needs-you' } }], next: { state: 'idle', reason: 'done' }, ending: 'needs', ring: 'attention', mark: 'needs', whole: LEFT_STEP },
    ].map(({ name, rows = runRows, next, card, ending, ring, mark, whole }) => ({
      name,
      state: RUNNING,
      running: !ending,
      rows,
      unattended: true,
      view0: 'orb',
      act: async (page, ctl) => {
        await stepSaid(page)
        if (card) ctl.push('chat_message', onSlot(TYPE_CARD))
        if (ending) await endRun(page, ctl, agentState(next), ending)
        else if (next) ctl.setState(agentState(next))
        await page.locator(`[data-testid="desktop-agent-ring"][data-ring="${ring}"]`).waitFor({ timeout: 10_000 })
      },
      check: async page => {
        // The mark springs in.
        await page.waitForTimeout(600)
        await iconAlone(page, mark)
        if (card) assert('the card is heard', (await page.getByTestId('desktop-agent-card-said').textContent()) !== '')
      },
      after: whole && (async page => {
        await page.mouse.move(18, 18)
        await page.getByTestId('desktop-agent-mark-face').waitFor({ timeout: 5_000 })
        await page.locator('[data-desktop-agent-surface][data-morphing="false"]').waitFor({ timeout: 5_000 })
        const cut = await page.getByTestId('desktop-agent-caption').evaluate(el => {
          const box = el.parentElement, end = el.getBoundingClientRect().bottom
          return { words: el.textContent, hidden: box.scrollHeight - box.clientHeight, below: end - document.querySelector('[data-testid="desktop-agent-surface"]').getBoundingClientRect().bottom }
        })
        assert('all of the step reads under the pointer', cut.words.includes(whole) && cut.hidden <= 0 && cut.below <= 0, JSON.stringify(cut))
        await page.mouse.move(300, 300)
        await page.locator('[data-testid="desktop-agent-panel"][data-view="orb"]').waitFor({ timeout: 5_000 })
        await page.waitForTimeout(600)
        await iconAlone(page, null)
      }),
    })),
    {
      // The pointer rests on the working icon: Stop and the step come in, and no Pause.
      name: 'panel-working-revealed',
      state: RUNNING,
      running: true,
      rows: runRows,
      unattended: true,
      view0: 'orb',
      keepPointer: true,
      act: async page => {
        await stepSaid(page)
        await page.mouse.move(18, 18)
        await viewIs(page, 'mark')
      },
      check: async page => {
        await stopInItsSlot(page)
        assert('no Pause on the row', (await page.getByTestId('desktop-agent-pause').count()) === 0)
        const controls = await page.getByTestId('desktop-agent-mark-face').evaluate(face => [...face.querySelectorAll('button')].map(b => b.dataset.testid).join())
        assert('two controls: Stop and the orb', controls === 'desktop-agent-stop,desktop-agent-mark', controls)
        const cue = await boxIn(page, 'desktop-agent-open-cue')
        assert('the chevron says a press opens the run, at the far end', await page.getByTestId('desktop-agent-open-cue').isVisible() && cue.x + cue.width > (await frameWidth(page)) - 24, JSON.stringify(cue))
        assert('the newest step', (await page.getByTestId('desktop-agent-chip-word').innerText()).includes('Click in Notes'))
        assert('the reveal moved no focus', await page.evaluate(() => document.activeElement === document.body))
      },
    },
    {
      // Keys only, the pointer never on the panel: Tab brings the row, and Tab
      // and Shift+Tab walk Stop and the orb, across the shell's wrap at either end.
      name: 'panel-working-tab-order',
      state: RUNNING,
      running: true,
      rows: runRows,
      unattended: true,
      view0: 'orb',
      act: async page => {
        await stepSaid(page)
        await wrapLikeTheShell(page)
        await page.getByTestId('desktop-agent-orb').evaluate(el => el.focus())
        await page.waitForTimeout(300)
        assert('a focus a program gives shows no face', (await panelOf(page).getAttribute('data-view')) === 'orb')
        await page.evaluate(() => document.activeElement.blur())
        await pressLikeAPerson(page, 'Tab')
        await viewIs(page, 'mark')
        await page.getByTestId('desktop-agent-mark').focus()
        const walk = [
          ['Tab', 'desktop-agent-stop'],
          ['Tab', 'desktop-agent-mark'],
          ['Shift+Tab', 'desktop-agent-stop'],
          ['Shift+Tab', 'desktop-agent-mark'],
        ]
        let from = 'desktop-agent-mark'
        for (const [key, to] of walk) {
          await pressLikeAPerson(page, key)
          const now = await page.evaluate(() => document.activeElement?.getAttribute('data-testid'))
          const step = `${key} from ${from}`
          assert(`${step} reaches ${to}`, now === to, String(now))
          assert(`${step}: the keyboard focus inside keeps the row`, (await panelOf(page).getAttribute('data-view')) === 'mark')
          await stopInItsSlot(page)
          from = to
        }
      },
      check: async page => {
        await stopInItsSlot(page)
        assert('shown by the keyboard alone', !(await page.getByTestId('desktop-agent-surface').evaluate(el => el.matches(':hover'))))
        await orbFocusOnEdge(page, assert, 'desktop-agent-mark')
      },
    },
    {
      // The send is on its way: the ask has not answered yet.
      name: 'panel-sending',
      state: agentState(),
      input: 'typing',
      view0: 'pill',
      routes: (path, route, method) => (path === '/api/computer-use/desktop-agent/ask' && method === 'POST' ? new Promise(() => {}) : false),
      act: async page => {
        await page.getByTestId('desktop-agent-field').fill('Add milk to my groceries note')
        await page.getByTestId('desktop-agent-send').click()
        await page.locator('[data-testid="desktop-agent-ring"][data-ring="sending"]').waitFor({ timeout: 10_000 })
        await viewIs(page, 'mark')
      },
      check: async page => {
        await stopInItsSlot(page)
        assert('Stop while it sends', (await page.getByTestId('desktop-agent-stop').getAttribute('aria-label')) === 'Stop')
        const words = page.getByTestId('desktop-agent-chip-word')
        assert('the words on their way beside Stop', (await words.innerText()) === 'Add milk to my groceries note')
        assert('the words in full while they hold the width', (await words.evaluate(el => getComputedStyle(el).opacity)) === '1')
        assert('live from the send', (await panelOf(page).getAttribute('data-live')) === 'true')
      },
    },
    {
      // Stop pressed on the run's face, the run not stopped yet: the spinner
      // in the square's place, the word Stop beside it, and Stopping.
      name: 'panel-stopping',
      state: RUNNING,
      running: true,
      rows: runRows,
      view0: 'mark',
      act: async page => {
        await stepSaid(page)
        await page.getByTestId('desktop-agent-stop').click()
        await page.locator('[data-testid="desktop-agent-stop"][data-stop-busy="true"]').waitFor({ timeout: 5_000 })
      },
      check: async page => {
        await stopInItsSlot(page)
        const stop = page.getByTestId('desktop-agent-stop')
        assert('the spinner in the square\'s place', (await stop.locator('svg.lucide-loader-circle').count()) === 1 && (await stop.locator('svg.lucide-square').count()) === 0 && (await stop.getAttribute('aria-busy')) === 'true')
        assert('Stop still says Stop', (await stop.getAttribute('aria-label')) === 'Stop' && (await stop.getByTestId('desktop-agent-stop-word').innerText()).trim() === 'Stop')
        assert('Stopping on the face', (await page.getByTestId('desktop-agent-chip-word').innerText()).trim() === 'Stopping')
        assert('the stopping ring', (await ringOf(page)) === 'stopping')
      },
    },
    {
      // Paused, with a step short enough to fit: the face says it whole.
      name: 'panel-paused-step',
      state: agentState({ state: 'paused', reason: 'takeover', target_app: 'TV' }),
      running: true,
      rows: [REQUEST, call('c1', 'computer_launch_app', { app: 'TV' }, true)],
      view0: 'mark',
      act: async page => {
        await page.getByTestId('desktop-agent-paused-step').waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const words = (await page.getByTestId('desktop-agent-chip-word').innerText()).replaceAll('\u00a0', ' ').trim()
        assert('Paused · Open TV, the step whole, the words as wide as they are', words === 'Paused · Open TV' && await pausedWordsFit(page), words)
        assert('the paused ghost', (await ghostMoodOf(page)) === 'paused')
        assert('Resume, and Stop with its word', await page.getByTestId('desktop-agent-resume').isVisible() && (await page.getByTestId('desktop-agent-stop-word').innerText()).trim() === 'Stop')
      },
    },
    {
      // A run that ended done with no reply.
      name: 'panel-done-quiet',
      state: RUNNING,
      rows: [REQUEST, LAUNCHED, READ, CLICKED],
      view0: 'mark',
      act: (page, ctl) => endRun(page, ctl, agentState({ state: 'idle', reason: 'done' }), 'done'),
      check: async page => {
        assert('the check in the slot', (await page.getByTestId('desktop-agent-slot').getAttribute('data-desktop-agent-slot')) === 'done')
        assert('Done, with no reply', (await page.getByTestId('desktop-agent-chip-word').innerText()).trim() === 'Done' && (await page.getByTestId('desktop-agent-caption').count()) === 0)
        assert('the chevron says a press opens the run', await page.getByTestId('desktop-agent-open-cue').isVisible())
        assert('the done ring', (await ringOf(page)) === 'done')
        assert('no Stop once it ended', (await page.getByTestId('desktop-agent-stop').count()) === 0)
      },
    },
    {
      // Not done, with a reply that says why: the reason reads in full, on up
      // to three lines, as a reply does.
      name: 'panel-refused-reason',
      state: RUNNING,
      rows: REFUSED_ROWS,
      view0: 'mark',
      act: async (page, ctl) => {
        await page.locator('[data-testid="desktop-agent-panel"][data-live="true"]').waitFor({ timeout: 10_000 })
        // The reply comes while the run is live, so the ending is this run's
        // whichever of the chat's first read and the State came first.
        const reason = said('I could not add milk: the click in Notes was refused, so the list is unchanged.')
        ctl.history([...REFUSED_ROWS, reason])
        for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        ctl.push('chat_message', onSlot(reason))
        await endRun(page, ctl, agentState({ state: 'idle' }), 'not-done')
      },
      check: async page => {
        assert('Not done', (await page.getByTestId('desktop-agent-chip-word').innerText()).trim() === 'Not done')
        assert('the warning triangle in the slot, no cross', (await page.locator('[data-desktop-agent-slot="notdone"] svg.lucide-triangle-alert').count()) === 1 && (await page.locator('[data-desktop-agent-slot="notdone"] svg.lucide-x').count()) === 0)
        const caption = page.getByTestId('desktop-agent-caption')
        assert('the reply is the reason', (await caption.innerText()).includes('the list is unchanged'), await caption.innerText())
        assert('on more than one line', (await caption.evaluate(el => el.getClientRects().length)) > 1)
        assert('the reason reads in full', await caption.evaluate(el => el.parentElement.scrollHeight <= el.parentElement.clientHeight + 1))
      },
    },
    {
      // A done run whose session's voice then fails: the ending stays as the
      // run made it, and the error is its error line, an ErrorNotice, never
      // the words.
      name: 'panel-ended-voice-error',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRunsDone(kit)(page, ctl)
        ctl.hear('error', { code: 'stt_model_missing', message: 'session failed' })
        await page.getByTestId('desktop-agent-ending-error').waitFor({ timeout: 10_000 })
      },
      check: async page => {
        assert('the reply stays', (await page.getByTestId('desktop-agent-caption').innerText()).includes('Added milk'))
        const line = page.getByTestId('desktop-agent-ending-error')
        const said = (await line.innerText()).trim()
        assert('Open settings under it', (await page.getByTestId('desktop-agent-voice-download').innerText()).trim() === 'Open settings')
        assert('the error line, an alert, says what failed', (await line.getAttribute('role')) === 'alert' && said.length > 0 && await line.isVisible(), said)
        const cut = await line.evaluate(el => [...el.querySelectorAll('*')].filter(node => node.scrollHeight > node.clientHeight + 1 && getComputedStyle(node).overflowY === 'hidden').length)
        assert('the error reads in full, with where to go', cut === 0 && said.endsWith('Open settings to download it.'), JSON.stringify({ cut, said }))
        assert('the words hold no error', !(await page.getByTestId('desktop-agent-chip').innerText()).includes(said))
        const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
        const box = await line.boundingBox()
        assert('the error line in view', box.y + box.height <= frame.y + frame.height + 0.5, JSON.stringify({ box, frame }))
      },
    },
    {
      // A Pause that did not go through is said while the run is live. Once
      // the run is over there is nothing left to pause: the face says how it
      // ended, and nothing else.
      name: 'check-pause-failed-then-done',
      shot: false,
      state: RUNNING,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'mark',
      routes: (path, route, method) => (path === '/api/computer-use/desktop-agent/pause' && method === 'POST' ? route.fulfill({ status: 500, contentType: 'application/json', body: '{}' }).then(() => true) : false),
      act: async (page, ctl) => {
        await page.getByTestId('desktop-agent-mark').click()
        await viewIs(page, 'island')
        await page.getByTestId('desktop-agent-pause').click()
        await page.getByTestId('desktop-agent-error').waitFor({ timeout: 5_000 })
        // The way back: the chevron at the row's end, then the orb takes it up again.
        const row = await page.getByTestId('desktop-agent-run-row').getByTestId('desktop-agent-open-cue').boundingBox()
        await page.mouse.click(row.x + row.width / 2, row.y + row.height / 2)
        await viewIs(page, 'mark')
        await endRun(page, ctl, agentState({ state: 'idle' }), 'done')
        assert('no error left on the ended face', (await page.getByRole('alert').count()) === 0)
      },
    },
    // A failed voice: its two ways out on the row, and its error, with a cause
    // in it or not, on the line under them.
    ...[
      { name: 'panel-voice-failed', code: 'stt_session_failed', cause: 'again', way: 'desktop-agent-voice-retry:Retry' },
      { name: 'panel-voice-failed-cause', code: 'stt_model_missing', cause: 'Open settings to download it.', way: 'desktop-agent-voice-download:Open settings' },
    ].map(({ name, code, cause, way }) => ({
      name,
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        ctl.hear('error', { code, message: 'session failed' })
        await page.getByTestId('desktop-agent-voice-failed').waitFor({ timeout: 10_000 })
        await page.evaluate(() => document.activeElement?.blur())
      },
      check: async page => {
        const row = page.getByTestId('desktop-agent-voice-failed')
        assert('two words on the face', (await row.innerText()).includes('Voice failed'))
        const lines = await page.getByTestId('desktop-agent-voice-error').allTextContents()
        assert('the error on its line', lines.length === 1 && lines[0].includes(cause), lines.join())
        assert('one alert says it, the ErrorNotice', (await page.getByRole('alert').count()) === 1 && (await page.getByTestId('desktop-agent-voice-error').getAttribute('role')) === 'alert')
        const actions = await row.evaluate(el => [...el.querySelectorAll('button:not([data-testid="desktop-agent-hide"])')].map(b => `${b.dataset.testid}:${b.textContent.trim()}`).join())
        assert('two actions: Retry, or the settings another try waits for, then Type instead', actions === `${way},desktop-agent-type-instead:Type instead`, actions)
        assert('the error ring', (await ringOf(page)) === 'error')
        assert('no button shows a keyboard ring', await page.evaluate(() => !document.activeElement?.matches('button:focus-visible')))
        assert('the stopped ghost', (await ghostMoodOf(page)) === 'stopped')
        assert('the ghost is no button beside them', (await page.getByTestId('desktop-agent-orb').count()) === 0)
      },
    })),
    {
      // The card has just come: shot inside ARM_MS, before Allow takes a press.
      name: 'panel-approval-arming',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'mark',
      act: async (page, ctl) => {
        // A push made before the page's socket opened reaches no one, and a
        // page whose clock is held opens no other.
        for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        await page.waitForTimeout(300)
        // The clock holds before the card comes, so the time below is counted
        // from its first frame, however fast the machine is.
        await holdClock(page)
        ctl.push('chat_message', onSlot(TYPE_CARD))
      },
      // The surface's 320 ms move, then 240 ms into the arm's 500: the card
      // stands alone, with Allow at .71 (.45 and 240/500 of the rest).
      at: 560,
      face: '[data-testid="desktop-agent-approval"]',
      moment: async page => ({
        armed: await page.getByTestId('desktop-agent-approval').getAttribute('data-armed'),
        allow: await page.getByTestId('desktop-agent-allow').getAttribute('aria-disabled'),
        fade: Number(await page.getByTestId('desktop-agent-allow').locator('xpath=..').evaluate(el => getComputedStyle(el).opacity)),
      }),
      check: async (page, seen) => {
        assert('Allow takes no press in its first 0.5 s', seen.armed === 'false' && seen.allow === 'true', JSON.stringify(seen))
        // Read and shot at the same instant: the shot shows Allow fading in.
        assert('Allow still short of full, in the shot', seen.fade <= 0.75, JSON.stringify(seen))
        assert('nothing on the card holds the focus', await page.evaluate(() => !document.activeElement?.closest('[data-testid="desktop-agent-approval"]')))
        const stop = await stopInItsSlot(page)
        await namedStopOn(page, 'desktop-agent-approval')
        const allow = await boxIn(page, 'desktop-agent-allow')
        assert('Allow lands well clear of Stop', allow.x - (stop.x + stop.width) >= CLEAR_OF_STOP && allow.y > stop.y, JSON.stringify({ stop, allow }))
        assert('the waving ghost', (await ghostMoodOf(page)) === 'waiting')
        assert('the attention ring', (await ringOf(page)) === 'attention')
      },
    },
    {
      // Choose how to allow shows the two scopes under the card's buttons, in
      // its own flow: the panel grows the window to hold them, so nothing
      // covers the command and each scope reads in full inside the window.
      name: 'panel-deny-override-scopes',
      state: agentState({ state: 'running', target_app: 'Terminal' }),
      running: true,
      rows: OVERRIDE_ROWS,
      view0: 'island',
      keepPointer: true,
      act: async page => {
        const approval = page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]')
        await approval.waitFor({ timeout: 5_000 })
        await page.getByTestId('deny-override-trigger').click()
        await page.getByTestId('deny-override-scopes').waitFor({ timeout: 5_000 })
        // The scopes grew the card, so they wait out ARM_MS again: shot armed.
        await approval.waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const inside = (a, b) => a && b && a.x >= b.x - 0.5 && a.y >= b.y - 0.5 && a.x + a.width <= b.x + b.width + 0.5 && a.y + a.height <= b.y + b.height + 0.5
        const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
        const body = await page.getByTestId('desktop-agent-approval-body').boundingBox()
        const command = await page.getByTestId('deny-override-command').boundingBox()
        assert('the command in view, inside the window', inside(command, frame) && inside(command, body), JSON.stringify({ command, body, frame }))
        assert('nothing covers the command', await page.getByTestId('deny-override-command').evaluate(el => {
          const r = el.getBoundingClientRect()
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
          return Boolean(hit && el.contains(hit))
        }))
        assert('no menu over the card', (await page.getByRole('menu').count()) === 0)
        const rows = page.getByTestId('deny-override-scopes').getByRole('button')
        const words = await rows.allInnerTexts()
        assert('Allow once, then Allow for this session', words.length === 2 && words[0].startsWith('Allow once') && words[1].startsWith('Allow for this session'), JSON.stringify(words))
        for (let i = 0; i < 2; i += 1) {
          const row = rows.nth(i)
          const box = await row.boundingBox()
          assert(`scope ${i + 1} inside the window and in view`, inside(box, frame) && inside(box, body), JSON.stringify({ box, body, frame }))
          assert(`scope ${i + 1} reads in full`, await row.evaluate(el => el.scrollHeight <= el.clientHeight + 1 && el.scrollWidth <= el.clientWidth + 1))
        }
        assert('the rule\'s Details, collapsed', (await page.getByTestId('deny-override-details').getAttribute('open')) === null)
        assert('the card still waits', (await page.getByTestId('desktop-agent-approval').count()) === 1)
      },
    },
    {
      // The first of three pages: Previous off, the page, Next.
      name: 'panel-question-multi',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'island',
      questions: [PAGES],
      act: page => showCard(page, 'Which note should I add it to?'),
      check: async page => {
        await pagedAt(page, 1)
        assert('Next in Submit\'s place', (await card(page).getByTestId('compact-question-next').count()) === 1 && (await card(page).getByTestId('compact-question-submit').count()) === 0)
        assert('what Dismiss does, on screen', await card(page).getByTestId('compact-question-dismiss-hint').isVisible())
        await stopInItsSlot(page)
        await namedStopOn(page, 'compact-question-card')
      },
    },
    {
      // The middle page, a question of several answers: two boxes on.
      name: 'panel-question-pages',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'island',
      questions: [PAGES],
      act: async page => {
        await showCard(page, 'Which note should I add it to?')
        await toPage(page, 2, 'Which lists should I add it to?')
        await card(page).getByRole('button', { name: 'Groceries' }).click()
        await card(page).getByRole('button', { name: 'Pantry' }).click()
        await armed(page)
      },
      check: async page => {
        await pagedAt(page, 2)
        const on = await card(page).getByRole('button', { pressed: true }).allInnerTexts()
        assert('two answers on', on.map(t => t.trim()).join() === 'Groceries,Pantry', on.join())
        const boxes = await card(page).getByTestId('compact-question-choices').getByRole('button').evaluateAll(pills => pills.map(p => p.querySelector('span[aria-hidden="true"]')?.className.includes('rounded-[3px]') ?? false))
        assert('each answer carries its box', boxes.length === 3 && boxes.every(Boolean), JSON.stringify(boxes))
        const tops = await card(page).getByTestId('compact-question-choices').getByRole('button').evaluateAll(pills => pills.map(p => Math.round(p.getBoundingClientRect().top)))
        assert('one answer in each row', new Set(tops).size === 3, tops.join())
        assert('the header is a prefix', (await card(page).getByTestId('compact-question-header').innerText()).trim().toLowerCase() === 'lists')
      },
    },
    {
      // The last page, nothing answered yet: what is still unanswered, and Submit.
      name: 'panel-question-last-page',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'island',
      questions: [PAGES],
      act: async page => {
        await showCard(page, 'Which note should I add it to?')
        await toPage(page, 3, 'Should it go at the top?')
      },
      check: async page => {
        await pagedAt(page, 3)
        const left = (await card(page).getByTestId('compact-question-unanswered').innerText()).trim()
        assert('what is still unanswered', left === '3 still unanswered', left)
        assert('Submit, waiting for every answer', await card(page).getByTestId('compact-question-submit').isVisible() && await card(page).getByTestId('compact-question-submit').isDisabled())
      },
    },
    {
      name: 'panel-question-limit',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'island',
      questions: [QUESTION],
      act: async page => {
        await showCard(page, 'Which note should I add it to?')
        const words = 'Put it under the eggs, please. '.repeat(Math.ceil(NEAR_LIMIT / 31)).slice(0, NEAR_LIMIT)
        await card(page).getByTestId('compact-question-answer').fill(words)
        await card(page).getByTestId('custom-answer-chars-left').getByText('characters left').waitFor({ timeout: 5_000 })
        await card(page).getByTestId('compact-question-answer').blur()
        await armed(page)
      },
      check: async page => {
        const left = (await card(page).getByTestId('custom-answer-chars-left').innerText()).trim()
        assert('the count shows near the limit', left === `${ASK_ANSWER_LIMIT - NEAR_LIMIT} characters left`, left)
        assert('Submit takes the words', await card(page).getByTestId('compact-question-submit').isEnabled())
      },
    },
    {
      // A 500-character question, taller than the room: the head row keeps
      // Stop and no words, the question scrolls in its own 96 pt box over the
      // choices, and Dismiss and Submit stay pinned under them.
      name: 'panel-question-long',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'island',
      questions: [LONG],
      act: page => showCard(page, LONG_START),
      check: async page => {
        await stopInItsSlot(page)
        await namedStopOn(page, 'compact-question-card')
        await fixedHead(page)
        const question = await questionBox(page)
        assert('the question scrolls in its 96 pt box, at its top', question.scrolls && question.top === 0 && question.height <= 96.5, JSON.stringify(question))
        assert('its foot fades: more lies below', question.below && !question.above, JSON.stringify(question))
        assert('the first choice shows under it', await card(page).getByRole('button', { name: '今のまま残す' }).isVisible())
        await pinnedInView(page, 'compact-question-submit')
        await pinnedInView(page, 'compact-question-dismiss')
        await pinnedInView(page, 'compact-question-dismiss-hint')
      },
    },
    {
      // The same card with its question scrolled to its end: its top fades,
      // Submit and Dismiss in view, Stop still in its slot above them.
      name: 'panel-question-long-end',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'island',
      questions: [LONG],
      act: async page => {
        await showCard(page, LONG_START)
        // As a person does: the wheel over the question to its end, then a
        // press on a choice.
        const question = card(page).getByTestId('compact-question-text')
        const box = await question.boundingBox()
        await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
        for (let i = 0; i < 12 && !(await question.evaluate(el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1)); i += 1) {
          await page.mouse.wheel(0, 120)
          await page.waitForTimeout(80)
        }
        await card(page).getByRole('button', { name: '今のまま残す' }).click()
        await armed(page)
      },
      check: async page => {
        await stopInItsSlot(page)
        await fixedHead(page)
        await pinnedInView(page, 'compact-question-submit')
        await pinnedInView(page, 'compact-question-dismiss')
        assert('Submit takes the answer', await card(page).getByTestId('compact-question-submit').isEnabled())
        const question = await questionBox(page)
        assert('at the question\'s end, its top fades: more lies above', question.above && !question.below, JSON.stringify(question))
      },
    },
    {
      // A request longer than the card's room: it scrolls with its answers
      // under the head row, which keeps Stop in view.
      name: 'panel-approval-long',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, LONG_TYPE_CARD],
      view0: 'island',
      act: page => page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 }),
      check: async page => {
        await stopInItsSlot(page)
        await namedStopOn(page, 'desktop-agent-approval')
        const body = await page.getByTestId('desktop-agent-approval-body').evaluate(el => ({ top: el.scrollTop, scrolls: el.scrollHeight > el.clientHeight + 1, whole: el.querySelector('[data-testid="desktop-agent-approval-request"]').textContent.endsWith('.'), below: el.hasAttribute('data-more-below'), above: el.hasAttribute('data-more-above') }))
        assert('the body scrolls, the request whole in it, its foot fading', body.top === 0 && body.scrolls && body.whole && body.below && !body.above, JSON.stringify(body))
        assert('words beside Deny say where the way to allow is', (await page.getByTestId('desktop-agent-allow-at-end').innerText()).trim() === 'To allow, scroll to the end')
        const [deny, frame] = [await page.getByTestId('desktop-agent-deny').boundingBox(), await page.getByTestId('desktop-agent-frame').boundingBox()]
        assert('Deny in view with nothing scrolled, Allow at the end of the scroll', deny.y + deny.height <= frame.y + frame.height + 0.5 && (await page.getByTestId('desktop-agent-approval-body').getByTestId('desktop-agent-allow').count()) === 1 && (await page.getByTestId('desktop-agent-approval-body').getByTestId('desktop-agent-deny').count()) === 0, JSON.stringify({ deny, frame }))
      },
    },
    {
      // The same card with its body scrolled to its end with the wheel.
      name: 'panel-approval-long-end',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, LONG_TYPE_CARD],
      view0: 'island',
      act: async page => {
        await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 })
        const body = page.getByTestId('desktop-agent-approval-body')
        const box = await body.boundingBox()
        await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
        for (let i = 0; i < 20 && !(await body.evaluate(el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1)); i += 1) {
          await page.mouse.wheel(0, 120)
          await page.waitForTimeout(80)
        }
      },
      check: async page => {
        await stopInItsSlot(page)
        const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
        for (const id of ['desktop-agent-deny', 'desktop-agent-allow']) {
          const box = await page.getByTestId(id).boundingBox()
          assert(`${id} in view`, box && box.y + box.height <= frame.y + frame.height + 0.5, JSON.stringify({ box, frame }))
        }
        assert('no words for it any more: Allow is in view', (await page.getByTestId('desktop-agent-allow-at-end').count()) === 0)
        assert('its top fades: more of the request lies above', await page.getByTestId('desktop-agent-approval-body').evaluate(el => el.hasAttribute('data-more-above') && !el.hasAttribute('data-more-below')))
      },
    },
    {
      // The shell placed the window again (`setBounds`): the same size at a
      // new place, with no resize and no render. A press on Allow then is
      // refused and starts the arm over, and Allow keeps its look: a press
      // the person just made does not dim it again.
      name: 'panel-approval-moved',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, TYPE_CARD],
      view0: 'island',
      routes: (path, route, method) => {
        if (path !== `/api/chat/slots/${SLOT}/approve` || method !== 'POST') return false
        approvalsSent += 1
        return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }).then(() => true)
      },
      act: async page => {
        approvalsSent = 0
        await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 })
        await page.evaluate(() => Object.defineProperty(window, 'screenX', { configurable: true, get: () => 140 }))
        await page.getByTestId('desktop-agent-allow').click()
      },
      moment: async page => ({
        armed: await page.getByTestId('desktop-agent-approval').getAttribute('data-armed'),
        allow: await page.getByTestId('desktop-agent-allow').getAttribute('aria-disabled'),
        fade: Number(await page.getByTestId('desktop-agent-allow').locator('xpath=..').evaluate(el => getComputedStyle(el).opacity)),
      }),
      check: async (page, seen) => {
        assert('the press after the move sent nothing', approvalsSent === 0, String(approvalsSent))
        assert('Allow keeps its look after the refused press: not dimmed again, in the shot', seen.armed === 'true' && seen.allow === null && seen.fade === 1, JSON.stringify(seen))
        await stopInItsSlot(page)
      },
    },
    // Trust: a yes that covers the rest of the session names every scope on its
    // button, over it that the command cannot be undone. An ordinary card, and a
    // security rule's whose server takes that one answer.
    ...[
      { name: 'panel-approval-session', rows: [REQUEST, { ...TYPE_CARD, content: 'Tool: aws ec2 terminate-instances', meta: { ...TYPE_CARD.meta, session_allow: 'aws ec2' } }], answer: 'desktop-agent-allow', words: 'Allow for this session: all aws ec2 commands' },
      { name: 'panel-deny-override-session', rows: OVERRIDE_ROWS.map(row => (row.role === 'permission' ? { ...row, meta: { ...row.meta, deny_override_session_only: '1\naws ec2', deny_override_irreversible: 'It changes who can read these files.' } } : row)), answer: 'deny-override-session', words: 'aws ec2 commands' },
    ].map(({ name, rows, answer, words }) => ({
      name,
      state: RUNNING,
      running: true,
      rows,
      view0: 'island',
      act: page => page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 }),
      check: async page => {
        const button = page.getByTestId(answer)
        assert('the one answer names what it covers', (await button.innerText()).includes(words), await button.innerText())
        assert('no other allow, and no menu', (await page.getByTestId('deny-override-trigger').count()) === 0)
        assert('it says the command cannot be undone', await page.getByTestId('high-risk-line').isVisible())
        const [card, box, deny] = await Promise.all([page.getByTestId('desktop-agent-approval'), button, page.getByTestId('desktop-agent-deny')].map(at => at.boundingBox()))
        assert('the answer inside the card, clear of Deny', box.x >= card.x && box.x + box.width <= card.x + card.width + 0.5 && (deny.x + deny.width <= box.x || deny.y + deny.height <= box.y), JSON.stringify({ card, box, deny }))
        await stopInItsSlot(page)
      },
    })),
    {
      // Outside Trust, a cloud command that cannot be undone: the chat's own
      // warning with its reason over the answers, and Allow outlined.
      name: 'panel-approval-risk',
      state: RUNNING,
      running: true,
      rows: [REQUEST, { ...TYPE_CARD, content: `Running: ${RISKY}`, meta: { ...TYPE_CARD.meta, tool_name: 'execute_bash', input: { command: RISKY }, is_shell: '1', full_command: RISKY, soft_confirm: '1', soft_confirm_why: RISKY_WHY } }],
      view0: 'island',
      act: page => page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 }),
      check: async page => {
        const risk = page.getByTestId('desktop-agent-approval-risk')
        assert('the warning and its reason, an alert', (await risk.getAttribute('role')) === 'alert' && (await risk.innerText()).includes(RISKY_WHY), await risk.innerText())
        const [allow, deny] = await Promise.all(['allow', 'deny'].map(id => page.getByTestId(`desktop-agent-${id}`).evaluate(el => ({ fill: getComputedStyle(el).backgroundColor, ink: getComputedStyle(el).color, y: el.getBoundingClientRect().y }))))
        assert('Allow outlined as Deny is, not filled', allow.fill === deny.fill && allow.ink === deny.ink, JSON.stringify({ allow, deny }))
        const box = await risk.boundingBox()
        const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
        assert('the warning in view over the answers', box.y >= frame.y && box.y + box.height <= deny.y + 0.5, JSON.stringify({ box, frame, deny }))
        await stopInItsSlot(page)
      },
    },
    {
      // An ordinary shell call with the agent's own words for its title: the
      // command in its box, then what else the call carries.
      name: 'panel-approval-purpose',
      state: RUNNING,
      running: true,
      rows: [REQUEST, { ...TYPE_CARD, content: `Running: ${TIDY}`, meta: { ...TYPE_CARD.meta, tool_name: 'execute_bash', is_shell: '1', full_command: TIDY, tool_purpose: TIDY_WHY, tool_call_id: 'call-tidy', tool_input: JSON.stringify({ command: TIDY, cwd: '/Users/me/Pictures', __tool_use_purpose: TIDY_WHY }) } }],
      view0: 'island',
      act: async (page, ctl) => {
        for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        ctl.push('tool_call', { slot: SLOT, tool: TIDY, kind: 'execute', purpose: TIDY_WHY, input_preview: TIDY, tool_call_id: 'call-tidy', is_shell: true })
        await page.getByTestId('desktop-agent-approval-request').getByText(TIDY_WHY).waitFor({ timeout: 5_000 })
        await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const card = page.getByTestId('desktop-agent-approval')
        const boxes = await card.getByRole('region').allInnerTexts()
        assert('the command, then the folder, and no key of the agent\'s own', boxes.join('|') === `${TIDY}|{"cwd":"/Users/me/Pictures"}`, boxes.join('|'))
        assert('each box has its name', (await card.innerText()).match(/command/gi)?.length === 1 && (await card.innerText()).includes('Input'), await card.innerText())
        await stopInItsSlot(page)
      },
    },
    {
      // A sub-agent whose start waits for a person says why over its answers.
      name: 'panel-approval-spawn',
      state: RUNNING,
      running: true,
      rows: [REQUEST, { ...TYPE_CARD, content: `[agent] ${SPAWN_WHY} spawn_run(Sort the holiday photos by year)`, meta: { mid: 'mid-spawn', approval_id: 'spawn:run-1', source: 'agent', registry: 'coordinator', approval_target: { origin: 'coordinator', id: 'spawn:run-1', slot: SLOT, instance: 'i-1' } } }],
      view0: 'island',
      act: page => page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 }),
      check: async page => {
        assert('titled by its task', (await page.getByTestId('desktop-agent-approval-request').innerText()).trim() === 'Sort the holiday photos by year')
        const reason = page.getByTestId('desktop-agent-approval-spawn')
        assert('the reason in full, over the answers', (await reason.innerText()).trim() === SPAWN_WHY && (await reason.boundingBox()).y < (await page.getByTestId('desktop-agent-allow').boundingBox()).y, await reason.innerText())
        await stopInItsSlot(page)
      },
    },
    {
      // A security rule whose server takes one answer only, for this call.
      name: 'panel-deny-override-once',
      state: RUNNING,
      running: true,
      rows: OVERRIDE_ROWS.map(row => (row.role === 'permission' ? { ...row, meta: { ...row.meta, deny_override_once_only: '1' } } : row)),
      view0: 'island',
      act: page => page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 }),
      check: async page => {
        assert('Allow once is the button itself, with no menu', (await page.getByTestId('deny-override-once').innerText()).trim() === 'Allow once' && (await page.getByTestId('deny-override-trigger').count()) === 0)
        await stopInItsSlot(page)
      },
    },
    {
      // A failed Allow in Spanish: the panel's own sentence under the card, in
      // full, and both answers still there.
      name: 'panel-approval-error-long',
      lang: 'es',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, TYPE_CARD],
      view0: 'island',
      routes: (path, route, method) => (path === `/api/chat/slots/${SLOT}/approve` && method === 'POST'
        ? route.fulfill({ status: 500, contentType: 'application/json', body: '{"error":"boom"}' }).then(() => true) : false),
      act: async page => {
        await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 })
        await page.getByTestId('desktop-agent-allow').click()
        await page.getByTestId('desktop-agent-approval-error').waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const line = await page.getByTestId('desktop-agent-approval-error').evaluate(el => ({ text: el.textContent, cut: [...el.querySelectorAll('*')].some(n => n.scrollHeight > n.clientHeight + 1 && getComputedStyle(n).overflowY !== 'visible') }))
        assert('the sentence in full, true of any card\'s answers', !line.cut && line.text.includes('Responde otra vez'), JSON.stringify(line))
        const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
        for (const id of ['desktop-agent-approval-request', 'desktop-agent-deny', 'desktop-agent-allow']) {
          const box = await page.getByTestId(id).boundingBox()
          assert(`${id} in view`, box && box.y + box.height <= frame.y + frame.height + 0.5, JSON.stringify({ box, frame }))
        }
        await stopInItsSlot(page)
      },
    },
    {
      // A run while the session listens, with no words kept: the run's Stop
      // with its word in the slot, then the level bars and Stop listening at
      // the far end. The two stops differ in name, tone, glyph and place.
      name: 'panel-run-row-listening',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, runRows)
        await stepSaid(page)
        await page.getByTestId('desktop-agent-mark-face').getByTestId('desktop-agent-stop-listening').waitFor({ timeout: 10_000 })
      },
      check: async page => {
        await stopInItsSlot(page)
        const controls = await rowControls(page, 'desktop-agent-mark-face')
        assert('two buttons: Stop and Stop listening', controls === 'desktop-agent-stop,desktop-agent-stop-listening', controls)
        const face = page.getByTestId('desktop-agent-mark-face')
        await stopSaysStop(face)
        await assertDangerStop(page)
        const listening = face.getByTestId('desktop-agent-stop-listening')
        const named = { name: await listening.getAttribute('aria-label'), tip: await listening.getAttribute('title'), shown: (await listening.innerText()).trim(), glyph: await listening.locator('[data-desktop-agent-glyph="circle-stop"]').count() }
        assert('Stop listening: its name, its tooltip and its word, with a recorder\'s stop', named.name === 'Stop listening' && named.tip === 'Stop listening' && named.shown === 'Stop listening' && named.glyph === 1, JSON.stringify(named))
        assert('the level bars: the session listens on', await face.getByTestId('desktop-agent-bars').isVisible())
        // Told apart at a glance: the run's is danger-edged, with a filled
        // square, in the slot; the listening's an accent capsule with a square
        // in a circle, at the far end past the bars.
        const apart = await face.evaluate(row => {
          const stop = row.querySelector('[data-testid="desktop-agent-stop"]')
          const voice = row.querySelector('[data-testid="desktop-agent-stop-listening"]')
          const bars = row.querySelector('[data-testid="desktop-agent-bars"]')
          const [s, v, b, r] = [stop, voice, bars, row].map(el => el.getBoundingClientRect())
          const tone = el => getComputedStyle(el).color
          return {
            tones: tone(stop) !== tone(voice),
            fills: getComputedStyle(stop).backgroundColor !== getComputedStyle(voice).backgroundColor,
            square: !!stop.querySelector('.lucide-square') && !voice.querySelector('.lucide-square'),
            place: v.left - s.right > 50 && b.right <= v.left + 0.5 && b.left >= s.right,
            end: Math.abs(r.right - v.right) < 8,
            gap: Math.round(v.left - s.right),
            sizes: `${Math.round(s.width)}x${Math.round(s.height)} ${Math.round(v.width)}x${Math.round(v.height)}`,
          }
        })
        assert('the run\'s Stop and Stop listening differ in tone, fill, glyph and place', ['tones', 'fills', 'square', 'place', 'end'].every(k => apart[k]), JSON.stringify(apart))
        const { width } = await face.boundingBox()
        assert('the session row is 300 to 340 pt', width >= 299.5 && width <= 340.5, String(width))
      },
    },
    {
      // Words kept during a run: Not sent and Send what you said have a row of
      // their own, as wide as the face goes; the row above stays as it was.
      name: 'panel-run-row-holding',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, runRows)
        await stepSaid(page)
        keepWords(ctl)
        await page.getByTestId('desktop-agent-kept-row').getByTestId('desktop-agent-take-heard').waitFor({ timeout: 10_000 })
      },
      check: async page => {
        await stopInItsSlot(page)
        const [run, kept] = [await rowControls(page, 'desktop-agent-chip'), await rowControls(page, 'desktop-agent-kept-row')]
        assert('the run\'s row: Stop and Stop listening, as with no words kept', run === 'desktop-agent-stop,desktop-agent-stop-listening', run)
        assert('the kept words\' row: Send what you said', kept === 'desktop-agent-take-heard', kept)
        await keptInFull(page)
      },
    },
    {
      // The run paused while the session listens: Stop and Resume with their
      // words, and Stop listening in the voice's row, with no level bars by
      // Resume's triangle.
      name: 'panel-run-row-paused',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, runRows)
        await stepSaid(page)
        ctl.setState(agentState({ state: 'paused', reason: 'takeover', target_app: 'Notes' }))
        await page.getByTestId('desktop-agent-mark-face').getByTestId('desktop-agent-resume').waitFor({ timeout: 10_000 })
      },
      check: async page => {
        await stopInItsSlot(page)
        const [run, voice] = [await rowControls(page, 'desktop-agent-chip'), await rowControls(page, 'desktop-agent-voice-bar')]
        assert('the run\'s row: Stop and Resume', run === 'desktop-agent-stop,desktop-agent-resume', run)
        assert('the voice\'s row: Stop listening', voice === 'desktop-agent-stop-listening', voice)
        assert('no level bars', (await page.getByTestId('desktop-agent-bars').count()) === 0)
        for (const [id, name] of [['desktop-agent-stop', 'Stop'], ['desktop-agent-resume', 'Resume'], ['desktop-agent-stop-listening', 'Stop listening']]) {
          const word = (await page.getByTestId('desktop-agent-mark-face').getByTestId(id).innerText()).trim()
          assert(`${name} shows its word`, word === name, word)
        }
        // The step in whole words or none: the characters in view, read off
        // their own boxes, end at a word's end, and never at a lone dot.
        const shown = await page.getByTestId('desktop-agent-chip-word').evaluate(el => {
          const box = el.getBoundingClientRect()
          const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT)
          let text = ''
          for (let node = walk.nextNode(); node; node = walk.nextNode()) {
            for (let i = 0; i < node.data.length; i += 1) {
              const range = document.createRange()
              range.setStart(node, i)
              range.setEnd(node, i + 1)
              const r = range.getBoundingClientRect()
              if (r.width > 0 && r.bottom <= box.bottom + 0.5 && r.right <= box.right + 0.5) text += node.data[i]
            }
          }
          return { text: text.replaceAll('\u00a0', ' ').trim(), full: el.textContent.replaceAll('\u00a0', ' ') }
        })
        const ends = shown.text.length === shown.full.length || shown.full.charAt(shown.text.length) === ' '
        assert('Paused, then the step in whole words or none', shown.text.startsWith('Paused') && shown.full.startsWith(shown.text) && ends && !shown.text.endsWith('·'), JSON.stringify(shown))
      },
    },
    // A voice that is not on, on the opened run whose run ended with no
    // step: the microphone blocked, and voice not set up. The notes line says
    // each with its own icon; the slot holds nothing.
    ...[
      { name: 'panel-stopped-mic-blocked', bridge: { mic: 'denied' }, note: 'desktop-agent-allow-mic' },
      { name: 'panel-stopped-voice-off', voice: false, note: 'desktop-agent-voice-off' },
    ].map(({ name, bridge, voice, note }) => ({
      name,
      state: agentState(),
      view0: 'pill',
      ...(bridge ? { bridge } : {}),
      ...(voice === false ? { voice } : {}),
      act: async (page, ctl) => {
        await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
        await page.getByTestId(note).waitFor({ timeout: 10_000 })
        // A state pushed before the page's socket opened reaches no one.
        for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        ctl.setState(RUNNING)
        await viewIs(page, 'mark')
        await page.getByTestId('desktop-agent-mark').click()
        await viewIs(page, 'island')
        ctl.setState(agentState({ state: 'idle', reason: 'stopped' }))
        await page.getByTestId('desktop-agent-run-row').getByTestId('desktop-agent-stop').waitFor({ state: 'detached', timeout: 10_000 })
      },
      check: async page => {
        const row = page.getByTestId('desktop-agent-run-row')
        assert('nothing in the opened run\'s slot', (await row.getByTestId('desktop-agent-slot').count()) === 0 && (await row.locator('svg.lucide-mic-off, svg.lucide-mic').count()) === 0)
        assert('the notes line says it, with its icon', await page.getByTestId(note).isVisible() && (await page.getByTestId(note).locator('svg.lucide-mic-off').count()) === 1)
      },
    })),
    {
      // A session whose next capture will not start closes and says so. Set
      // by a fixture: the page's AudioContext throws, and the wall clock moves
      // past the session's roll (`ROLL_AFTER_MS`, 240 s) before an endpoint,
      // so the capture rolls and the next one fails to start with no voice
      // error, as one on a microphone with no audio track does. The slot of
      // the run that follows says the listening stopped, and no voice failure
      // takes it. A `moment` scene, for its own clock; only the wall time
      // moves, so the motions keep the time they run on.
      name: 'panel-glyph-listening-stopped',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        const first = ctl.stt.at(-1)
        let asked = false
        first.onMessage(m => { if (typeof m === 'string') asked = true })
        await page.evaluate(() => { window.AudioContext = class { constructor() { throw new DOMException('The stream has no audio track', 'InvalidStateError') } } })
        await page.clock.setSystemTime(await page.evaluate(() => Date.now()) + 241_000)
        ctl.hear('endpoint', { complete: true })
        // The roll asks the stream for its last words; the stream gives none and closes.
        for (let waited = 0; !asked && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        assert('the roll ends the capture', asked)
        await first.close()
        await page.getByTestId('desktop-agent-listening-ended').waitFor({ timeout: 10_000 })
        // A run that starts under the notice opens to the island, for the notice.
        ctl.setState(RUNNING)
        await viewIs(page, 'island')
        ctl.setState(agentState({ state: 'idle', reason: 'stopped' }))
        await page.locator('[data-desktop-agent-slot="listening-stopped"]').waitFor({ timeout: 10_000 })
      },
      moment: async () => ({}),
      check: async page => {
        const slot = page.getByTestId('desktop-agent-run-row').locator('[data-desktop-agent-slot="listening-stopped"]')
        assert('the listening-stopped glyph in the opened run\'s slot', await slot.isVisible() && (await slot.locator('svg.lucide-mic-off').count()) === 1)
        assert('no control draws it', (await slot.locator('xpath=ancestor::button').count()) === 0 && (await page.locator('button .lucide-mic-off').count()) === 0)
        assert('no voice error in its place', (await page.getByTestId('desktop-agent-voice-error').count()) === 0 && (await page.getByTestId('desktop-agent-listening-ended').innerText()).trim() === 'Listening stopped')
      },
    },
    {
      // Words kept on the listening face under reduced motion, asked for
      // before the page loads (`reducedMotion`), as the system setting would:
      // no line runs out under Send, and the time left stands by Not sent.
      name: 'panel-heard-reduced-motion',
      reducedMotion: true,
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        keepWords(ctl)
        await page.getByTestId('desktop-agent-kept-row').getByTestId('desktop-agent-take-heard').waitFor({ timeout: 10_000 })
        await page.evaluate(() => document.activeElement?.blur())
      },
      check: async page => {
        assert('reduced motion', (await panelOf(page).getAttribute('data-motion')) === 'reduced')
        const row = page.getByTestId('desktop-agent-kept-row')
        assert('no line runs out under it', (await page.getByTestId('desktop-agent-take-heard-expiry').count()) === 0)
        const left = (await row.getByTestId('desktop-agent-take-heard-left').innerText()).trim()
        assert('what becomes of them, and when, in words', /^Discarded in [1-8]s$/.test(left), left)
        await keptInFull(page)
      },
    },
    {
      // Words kept on the opened run: Not sent and Send have the row under the
      // head, which keeps Stop, Pause and the orb.
      name: 'panel-opened-head-holding',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])
        await page.keyboard.press('ArrowDown')
        await viewIs(page, 'island')
        await page.getByTestId('desktop-agent-step').nth(1).waitFor({ timeout: 10_000 })
        keepWords(ctl)
        await page.getByTestId('desktop-agent-kept-row').getByTestId('desktop-agent-take-heard').waitFor({ timeout: 10_000 })
        await page.evaluate(() => document.activeElement?.blur())
      },
      check: async page => {
        await stopInItsSlot(page)
        const controls = await rowControls(page, 'desktop-agent-run-row')
        assert('the head row keeps Stop, Pause and the orb', controls === 'desktop-agent-stop,desktop-agent-pause,desktop-agent-collapse', controls)
        const kept = await rowControls(page, 'desktop-agent-kept-row')
        assert('Send what you said in the row under it', kept === 'desktop-agent-take-heard', kept)
        await keptInFull(page)
        assert('Stop listening on the request\'s row', await page.getByTestId('desktop-agent-field-row').getByTestId('desktop-agent-stop-listening').isVisible())
      },
    },
    {
      // An opened run with more steps than its window holds: the feed shows
      // the newest and fades its top, where the first steps are hidden.
      name: 'panel-island-long-feed',
      state: RUNNING,
      running: true,
      rows: [REQUEST, ...LONG_RUN],
      view0: 'mark',
      act: openRun,
      check: async page => {
        const feed = await scrollCue(page, 'desktop-agent-feed')
        assert('the feed scrolls and shows its newest step', feed.scrolls && feed.atEnd, JSON.stringify(feed))
        assert('its top fades and not its foot', feed.above && !feed.below, JSON.stringify(feed))
      },
    },
    {
      // A reply longer than its three lines streams in: it shows its newest
      // words and fades its top, where its start is hidden.
      name: 'panel-island-long-reply',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ, CLICKED],
      view0: 'mark',
      act: async (page, ctl) => {
        await openRun(page)
        LONG_REPLY.forEach((content, i) => ctl.push('chat_chunk', { slot: SLOT, seq: i + 1, content }))
        await page.getByTestId('desktop-agent-reply').getByText('I left it as it was', { exact: false }).waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const reply = await scrollCue(page, 'desktop-agent-reply')
        assert('the reply scrolls and shows its newest words', reply.scrolls && reply.atEnd, JSON.stringify(reply))
        assert('its top fades and not its foot', reply.above && !reply.below, JSON.stringify(reply))
      },
    },
    {
      // A refused ask on the panel's Permissions card: the row offers Open
      // System Settings and its line says where to look.
      name: 'panel-permissions-open-settings',
      state: agentState(),
      input: 'typing',
      view0: 'pill',
      bridge: { askAnswer: 'not_owner', grants: { accessibility: 'missing', screen_recording: 'granted' } },
      act: async page => {
        const card = page.getByTestId('desktop-agent-island').getByTestId('permissions-card')
        await card.getByTestId('permissions-allow-accessibility').click()
        await card.getByTestId('permissions-open-accessibility').waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const card = page.getByTestId('desktop-agent-island').getByTestId('permissions-card')
        const open = (await card.getByTestId('permissions-open-accessibility').innerText()).trim()
        assert('the row offers Open System Settings', open === 'Open System Settings', open)
        assert('Allow is gone', (await card.getByTestId('permissions-allow-accessibility').count()) === 0)
        const line = card.getByTestId('permissions-answer-accessibility')
        assert('the answer is the refusal', (await line.getAttribute('data-answer')) === 'not_owner')
        const text = (await line.innerText()).trim()
        assert('its line names that button', text.startsWith('Click Open System Settings, then'), text)
        assert('Screen Recording reads allowed', (await card.getByTestId('permissions-row-screen_recording').getAttribute('data-view')) === 'on')
        for (const grant of ['accessibility', 'screen_recording']) await grantRowReadsClear(page, grant)
        await wholePermissionsCard(page)
      },
    },
    {
      // A grant macOS applies only after a restart: Allowed, then Restart Kiro
      // Crew, and the line that says what a restart costs.
      name: 'panel-permissions-restart',
      state: agentState(),
      input: 'typing',
      view0: 'pill',
      bridge: { grants: { accessibility: 'granted', screen_recording: 'restart' } },
      act: async page => { await page.getByTestId('desktop-agent-island').getByTestId('permissions-restart-screen_recording').waitFor({ timeout: 10_000 }) },
      check: async page => {
        const card = page.getByTestId('desktop-agent-island').getByTestId('permissions-card')
        assert('Accessibility reads allowed', (await card.getByTestId('permissions-row-accessibility').getAttribute('data-view')) === 'on')
        const restart = card.getByTestId('permissions-restart-screen_recording')
        assert('Screen Recording offers Restart Kiro Crew', (await restart.innerText()).trim() === 'Restart Kiro Crew' && await restart.isEnabled())
        assert('Allowed beside it', (await card.getByTestId('permissions-on-screen_recording').innerText()).trim() === 'Allowed')
        const cost = (await card.getByTestId('permissions-restart-cost-screen_recording').innerText()).trim()
        assert('the restart line says what it costs', cost === 'Your open chats restart. Your messages stay.', cost)
        for (const grant of ['accessibility', 'screen_recording']) await grantRowReadsClear(page, grant)
        await wholePermissionsCard(page)
      },
    },
    {
      // The run ended while the person had it open, so its ending is read: the
      // next summons shows the typing face, with New beside the field.
      name: 'panel-typing-after-run',
      state: RUNNING,
      running: true,
      rows: runRows,
      input: 'typing',
      view0: 'mark',
      act: async (page, ctl) => {
        await openRun(page)
        const reply = said('I added **milk** to your Groceries note.')
        ctl.push('chat_chunk', { slot: SLOT, seq: 1, content: reply.content })
        ctl.history([...runRows.slice(0, -1), CLICKED, reply], { running: false })
        ctl.push('chat_done', { slot: SLOT, ts: new Date().toISOString() })
        ctl.setState(agentState({ state: 'idle', reason: 'done' }))
        await page.locator('[data-testid="desktop-agent-panel"][data-live="false"]').waitFor({ timeout: 10_000 })
        await page.getByTestId('desktop-agent-now').getByText('Done').waitFor({ timeout: 5_000 })
        assert('the run ended on the opened run', (await panelOf(page).getAttribute('data-view')) === 'island')
        await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
        await viewIs(page, 'pill')
      },
      check: async page => {
        const field = page.getByTestId('desktop-agent-field')
        assert('the field holds the keys', await field.evaluate(el => el === document.activeElement))
        const fresh = (await page.getByTestId('desktop-agent-new').innerText()).trim()
        const cut = await page.getByTestId('desktop-agent-field').evaluate(el => {
          const pen = document.createElement('canvas').getContext('2d')
          const { font, paddingLeft, paddingRight } = getComputedStyle(el)
          pen.font = font
          return pen.measureText(el.placeholder).width - (el.clientWidth - Number.parseFloat(paddingLeft) - Number.parseFloat(paddingRight))
        })
        assert('the empty field shows its words whole beside New', cut <= 0, String(cut))
        assert('New beside the field, with its word', fresh === 'New', fresh)
        assert('no steps and no reply on the typing face', (await page.getByTestId('desktop-agent-step').count()) === 0 && (await page.getByTestId('desktop-agent-reply').count()) === 0)
        assert('the idle ghost', (await ghostMoodOf(page)) === 'idle')
        const faces = await page.evaluate(() => window.__desktopAgentFixture.reports.map(r => r.tray))
        assert('the menu bar item was never told of an unread ending', faces.length > 0 && faces.every(face => face === 'rest'), faces.join())
      },
    },
  ]
}
