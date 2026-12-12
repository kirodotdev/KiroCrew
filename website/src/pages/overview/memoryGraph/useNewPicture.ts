/**
 * The Graph tab's one "new picture" path. A picture's graph ids and places hold
 * only for its build: when the picture is dropped (a gone check that could not
 * answer, a refusal) or a picture of another build is swapped in (a Refresh or a
 * background read after a rebuild), `drop` runs once, before anything is drawn
 * from the new one, and clears every piece of page state that holds an id of the
 * old one. A picture of the same build (a placement, a forget) keeps them.
 */
import { useEffect, useRef } from 'react'
import type { Picture } from './graphPicture'
import { sameBuild } from './nodeCache'

export function useNewPicture(picture: Picture | null, drops: number, drop: () => void): void {
  const last = useRef({ picture, drops })
  const run = useRef(drop)
  run.current = drop
  useEffect(() => {
    const was = last.current
    last.current = { picture, drops }
    // A drop counts even when the next picture came in before a render without one.
    if (was.drops !== drops || (was.picture && was.picture !== picture && (!picture || !sameBuild(was.picture.layout, picture.layout)))) run.current()
  }, [picture, drops])
}
