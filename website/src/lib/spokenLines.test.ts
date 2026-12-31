import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  _resetSpoken,
  lastHeard,
  noteAudible,
  noteReplyComplete,
  noteReplyStart,
  noteSpoken,
  noteVoiceCut,
  noteVoiceIdle,
  onReplyPlayed,
  playedSince,
  type ReplyPlayed,
} from './spokenLines'

describe('spokenLines', () => {
  afterEach(() => _resetSpoken())

  it('what the agent said last is its last line handed to speech, trimmed, until one plays', () => {
    noteSpoken('  First line. ')
    noteSpoken('Second line?')
    expect(lastHeard()).toBe('Second line?')
    noteAudible('First line.', 1_000)
    expect(lastHeard()).toBe('First line.')
  })

  it('ignores a blank line', () => {
    noteSpoken('Kept.')
    noteSpoken('   ')
    noteSpoken('')
    expect(lastHeard()).toBe('Kept.')
  })

  it('says nothing before a reply\'s first line', () => {
    noteSpoken('Old reply.')
    noteReplyStart()
    expect(lastHeard()).toBeNull()
  })
})

describe('spokenLines: what plays', () => {
  afterEach(() => _resetSpoken())

  it('keeps the line that plays however many lines are queued after it', () => {
    noteSpoken('Line 1.')
    noteAudible('Line 1.', 1_000)
    for (let i = 2; i <= 12; i++) noteSpoken(`Line ${i}.`)
    expect(playedSince(1_500)).toEqual(['Line 1.'])
    expect(lastHeard()).toBe('Line 1.')
  })

  it('a line only queued has not played', () => {
    noteSpoken('I found two windows.')
    noteSpoken('Next, open Safari.')
    noteAudible('I found two windows.', 1_000)
    expect(playedSince(1_000)).toEqual(['I found two windows.'])
    expect(playedSince(1_000)).not.toContain('Next, open Safari.')
  })

  it('keeps a line that stopped from the time asked about on, and forgets it before', () => {
    for (let i = 1; i <= 9; i++) noteSpoken(`Line ${i}.`)
    noteAudible('Line 1.', 1_000)
    noteAudible(null, 2_000)
    expect(playedSince(2_000)).toEqual(['Line 1.'])
    expect(playedSince(2_001)).toEqual([])
  })

  it('the next line playing ends the one before it', () => {
    for (let i = 1; i <= 9; i++) noteSpoken(`Line ${i}.`)
    noteAudible('Line 1.', 1_000)
    noteAudible('Line 2.', 3_000)
    expect(playedSince(3_000)).toEqual(['Line 1.', 'Line 2.'])
    expect(playedSince(3_001)).toEqual(['Line 2.'])
  })

  it('the same line noted again while it plays is one stretch', () => {
    noteAudible('Only line.', 1_000)
    noteAudible('Only line.', 1_200)
    expect(playedSince(1_000)).toEqual(['Only line.'])
  })
})

describe('spokenLines: a reply that played to its end', () => {
  let heard: ReplyPlayed[]
  let off: () => void
  const listen = () => {
    heard = []
    off = onReplyPlayed(played => heard.push(played))
  }
  afterEach(() => {
    off()
    _resetSpoken()
  })

  it('is told once, with its last line and when it ended', () => {
    listen()
    noteSpoken('I found two files.')
    noteSpoken('Which one should I open?')
    noteReplyComplete()
    noteAudible('I found two files.', 1_000)
    noteAudible('Which one should I open?', 3_000)
    noteAudible(null, 5_000)
    noteVoiceIdle(5_000)
    noteVoiceIdle(6_000)
    expect(heard).toEqual([{ last: 'Which one should I open?', at: 5_000 }])
  })

  it('is told the last line the voice read aloud, not a later one synthesized to no audio', () => {
    listen()
    noteSpoken('I found two files.')
    noteAudible('I found two files.', 1_000)
    noteSpoken('Should I continue?')
    noteAudible('Should I continue?', 2_000)
    noteAudible(null, 3_000)
    noteSpoken('🙂')
    noteReplyComplete()
    noteVoiceIdle(4_000)
    expect(heard).toEqual([{ last: 'Should I continue?', at: 3_000 }])
  })

  it('ended when its audio stopped, though the turn marked it complete long after', () => {
    listen()
    noteSpoken('Which one should I open?')
    noteAudible('Which one should I open?', 1_000)
    noteAudible(null, 2_000)
    noteVoiceIdle(2_000)
    expect(heard).toEqual([])
    noteReplyComplete()
    noteVoiceIdle(20_000)
    expect(heard).toEqual([{ last: 'Which one should I open?', at: 2_000 }])
  })

  it('marked complete before its audio stops, ended when the voice went quiet', () => {
    listen()
    noteSpoken('Which one should I open?')
    noteReplyComplete()
    noteAudible('Which one should I open?', 1_000)
    noteAudible(null, 2_000)
    noteVoiceIdle(2_000)
    expect(heard).toEqual([{ last: 'Which one should I open?', at: 2_000 }])
  })

  it('a reply none of whose lines played is told nothing, and takes no earlier reply\'s line or stop', () => {
    listen()
    noteSpoken('Done.')
    noteAudible('Done.', 1_000)
    noteAudible(null, 2_000)
    noteReplyComplete()
    noteVoiceIdle(2_000)
    noteReplyStart()
    noteSpoken('Should I continue?')
    noteReplyComplete()
    noteVoiceIdle(5_000)
    expect(heard).toEqual([{ last: 'Done.', at: 2_000 }])
  })

  it('a gap between its sentences is not its end', () => {
    listen()
    noteSpoken('Which one should I open?')
    noteAudible('Which one should I open?', 500)
    noteAudible(null, 1_000)
    noteVoiceIdle(1_000)
    expect(heard).toEqual([])
    noteSpoken('The first is older.')
    noteAudible('The first is older.', 1_500)
    noteAudible(null, 2_000)
    noteReplyComplete()
    noteVoiceIdle(2_000)
    expect(heard).toEqual([{ last: 'The first is older.', at: 2_000 }])
  })

  it('a reply that was stopped did not play to its end', () => {
    listen()
    noteSpoken('Which one should I open?')
    noteReplyComplete()
    noteAudible('Which one should I open?', 500)
    noteVoiceCut()
    noteAudible(null, 1_000)
    noteVoiceIdle(1_000)
    expect(heard).toEqual([])
  })

  it('a stop before its last line is handed to speech also counts', () => {
    listen()
    noteSpoken('I found two files.')
    noteAudible('I found two files.', 500)
    noteVoiceCut()
    noteAudible(null, 1_000)
    noteReplyComplete()
    noteVoiceIdle(1_000)
    expect(heard).toEqual([])
  })

  it('a reply cut early stays cut: the lines of it that play after do not make it whole', () => {
    listen()
    noteSpoken('I found two files.')
    noteVoiceCut()
    noteSpoken('Which should I open?')
    noteAudible('Which should I open?', 2_000)
    noteAudible(null, 3_000)
    noteReplyComplete()
    noteVoiceIdle(3_000)
    expect(heard).toEqual([])
  })

  it('the next line after a whole reply starts a new reply', () => {
    listen()
    noteSpoken('Done.')
    noteReplyComplete()
    noteVoiceCut()
    noteSpoken('Fresh one?')
    noteAudible('Fresh one?', 2_000)
    noteAudible(null, 3_000)
    noteReplyComplete()
    noteVoiceIdle(3_000)
    expect(heard).toEqual([{ last: 'Fresh one?', at: 3_000 }])
  })

  it('a new reply that starts after a cut one is whole of its own', () => {
    listen()
    noteSpoken('Stopped one?')
    noteVoiceCut()
    noteReplyStart()
    noteSpoken('Fresh one?')
    noteAudible('Fresh one?', 2_000)
    noteAudible(null, 3_000)
    noteReplyComplete()
    noteVoiceIdle(3_000)
    expect(heard).toEqual([{ last: 'Fresh one?', at: 3_000 }])
  })

  it('an unsubscribed listener hears nothing', () => {
    const listener = vi.fn()
    const stop = onReplyPlayed(listener)
    stop()
    listen()
    noteSpoken('Done.')
    noteAudible('Done.', 500)
    noteAudible(null, 1_000)
    noteReplyComplete()
    noteVoiceIdle(1_000)
    expect(listener).not.toHaveBeenCalled()
    expect(heard).toHaveLength(1)
  })
})
