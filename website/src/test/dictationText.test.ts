import { describe, expect, it } from 'vitest'
import {
  continuation, dictationSeparator, joinTranscript, mapSelectionThroughWrite, spliceDictationText, takeOver, transcriptTail,
} from '../lib/dictationText'

describe('dictation text boundaries', () => {
  it('inserts Chinese at the cursor without artificial spaces on either side', () => {
    expect(spliceDictationText('请处理', '继续', { start: 1, end: 1 })).toEqual({
      value: '请继续处理', caret: 3, replacementEnd: 3,
    })
  })

  it('replaces the selected region and restores the caret after Chinese speech', () => {
    expect(spliceDictationText('请删除处理', '继续', { start: 1, end: 3 })).toEqual({
      value: '请继续处理', caret: 3, replacementEnd: 3,
    })
  })

  it('keeps English words separated without moving the caret past the existing suffix', () => {
    expect(spliceDictationText('Pleaseprocess', 'continue', { start: 6, end: 6 })).toEqual({
      value: 'Please continue process', caret: 15, replacementEnd: 16,
    })
  })

  it('dictates immediately before an existing comma without moving or replacing the suffix', () => {
    expect(spliceDictationText('hello, world', 'there', { start: 5, end: 5 })).toEqual({
      value: 'hello there, world', caret: 11, replacementEnd: 11,
    })
  })

  it.each(['.', '!', '?', '; next', ': next', ')', ']', '}'])(
    'keeps existing closing punctuation %s attached to inserted speech', (suffix) => {
      expect(spliceDictationText(`hello${suffix}`, 'there', { start: 5, end: 5 })).toEqual({
        value: `hello there${suffix}`, caret: 11, replacementEnd: 11,
      })
    },
  )

  it('joins recognized punctuation to the preceding utterance without swallowing following words', () => {
    expect(joinTranscript(['hello', ', world', '!'])).toBe('hello, world!')
    expect(joinTranscript(['hello', 'there'])).toBe('hello there')
  })

  it('preserves existing spaces, newlines and tabs around the insertion', () => {
    expect(spliceDictationText('请\n\t处理', '继续', { start: 2, end: 2 })).toEqual({
      value: '请\n继续\t处理', caret: 4, replacementEnd: 4,
    })
    expect(spliceDictationText('Please  process', 'continue', { start: 7, end: 7 }).value).toBe('Please continue process')
  })

  it('uses the same joining rule when the composer has never had a caret', () => {
    expect(spliceDictationText('请', '继续', null)).toEqual({ value: '请继续', caret: 3, replacementEnd: 3 })
    expect(spliceDictationText('Please', 'continue', null).value).toBe('Please continue')
  })

  it('does not delete a selected draft when a hypothesis is withdrawn', () => {
    expect(spliceDictationText('请处理', '', { start: 0, end: 3 })).toEqual({
      value: '请处理', caret: 0, replacementEnd: 3,
    })
  })

  it('joins committed utterances and partials without deduplicating intentional repetition', () => {
    expect(joinTranscript(['继续', '继续', '，请处理。'])).toBe('继续继续，请处理。')
    expect(joinTranscript(['Please', 'continue', 'processing.'])).toBe('Please continue processing.')
    expect(dictationSeparator('𠀀', '𠀁')).toBe('')
  })

  it('keeps a mixed-script caption tail instead of discarding it before an English space', () => {
    expect(transcriptTail('旧内容新的字幕 hello world', 16)).toBe('新的字幕 hello world')
    expect(transcriptTail('an unfinishedword hello', 12)).toBe('hello')
    expect(transcriptTail('an unfinishedword你好', 10)).toBe('你好')
    expect(transcriptTail('unfinished, hello', 9)).toBe('hello')
    expect(transcriptTail('unfinished, hello', 7)).toBe('hello')
  })

  it('respects the UTF-16 caption budget without splitting supplementary Han characters', () => {
    expect(transcriptTail('𠀀𠀁𠀂', 5)).toBe('𠀁𠀂')
    expect(transcriptTail('a singleword', 4)).toBe('word')
    expect(transcriptTail('你好', 2)).toBe('你好')
    expect(transcriptTail('你好', 0)).toBe('')
  })
})

describe('the transcript segments the user has not taken over', () => {
  it('takes over only a live segment whose words were visible', () => {
    expect(takeOver({ parts: [], finals: 0 })).toBeNull()
    expect(takeOver({ parts: ['foo'], finals: 1 })).toBeNull()
    expect(takeOver({ parts: ['foo', 'bar'], finals: 1 })).toEqual({ seg: 1, words: 'bar' })
  })

  it('returns every segment when nothing was taken', () => {
    expect(continuation({ parts: ['foo', 'bar'], finals: 1 }, null).text).toBe('foo bar')
  })

  it('writes an exact extension of the finished segment', () => {
    expect(continuation(
      { parts: ['one hundred'], finals: 1 },
      { seg: 0, words: 'one' },
    ).text).toBe('hundred')
  })

  it('lands a finished segment whole when it is not an exact string extension', () => {
    expect(continuation(
      { parts: ['Hello world. How are you'], finals: 1 },
      { seg: 0, words: 'hello wor' },
    ).text).toBe('Hello world. How are you')
  })

  it('lands case or punctuation revisions whole', () => {
    expect(continuation(
      { parts: ['One hundred.'], finals: 1 },
      { seg: 0, words: 'one hundred' },
    ).text).toBe('One hundred.')
  })

  it('waits on a revised live segment and lands that segment whole when final', () => {
    const taken = { seg: 0, words: 'one hundred' }
    expect(continuation({ parts: ['100 dollars'], finals: 0 }, taken).text).toBe('')
    expect(continuation({ parts: ['100 dollars total'], finals: 1 }, taken).text).toBe('100 dollars total')
  })

  it('writes later segments whole regardless of a revision in the taken segment', () => {
    expect(continuation(
      { parts: ['100 dollars', 'and more'], finals: 1 },
      { seg: 0, words: 'one hundred' },
    ).text).toBe('100 dollars and more')
  })

  it('extends finished Thai text by its exact string suffix', () => {
    expect(continuation(
      { parts: ['ฉันรักคุณ'], finals: 1 },
      { seg: 0, words: 'ฉัน' },
    ).text).toBe('รักคุณ')
  })

  it('extends finished unspaced scripts and lands a revised one whole', () => {
    expect(continuation(
      { parts: ['你好世界'], finals: 1 },
      { seg: 0, words: '你好' },
    ).text).toBe('世界')
    expect(continuation(
      { parts: ['你好世界'], finals: 1 },
      { seg: 0, words: '你号' },
    ).text).toBe('你好世界')
  })

  it('keeps an empty final as a boundary before the next segment', () => {
    expect(continuation(
      { parts: ['', 'next words'], finals: 1 },
      { seg: 0, words: 'withdrawn' },
    ).text).toBe('next words')
  })
})

describe('where the live selection goes when the dictated words are rewritten', () => {
  const extent = (caret: number, replacementEnd = caret) => ({ caret, replacementEnd })

  it('follows the dictation from a caret at the end of the dictated words', () => {
    expect(mapSelectionThroughWrite({ start: 6, end: 6 }, 2, extent(6), extent(10))).toEqual({
      start: 10, end: 10,
    })
  })

  it('follows the dictation when no caret is known', () => {
    expect(mapSelectionThroughWrite(null, 2, extent(6), extent(10))).toEqual({ start: 10, end: 10 })
  })

  it('leaves a caret at or before the start of the dictated words', () => {
    expect(mapSelectionThroughWrite({ start: 2, end: 2 }, 2, extent(6), extent(10))).toEqual({
      start: 2, end: 2,
    })
    expect(mapSelectionThroughWrite({ start: 0, end: 1 }, 2, extent(6), extent(10))).toEqual({
      start: 0, end: 1,
    })
  })

  it('bounds a caret inside a shrinking replacement', () => {
    expect(mapSelectionThroughWrite({ start: 16, end: 16 }, 14, extent(20), extent(17))).toEqual({
      start: 16, end: 16,
    })
  })

  it('shifts a selection after the dictated words by how much they grew', () => {
    expect(mapSelectionThroughWrite({ start: 8, end: 11 }, 2, extent(6), extent(10))).toEqual({
      start: 12, end: 15,
    })
  })

  it('keeps a later selection on the same draft text when a hypothesis retracts', () => {
    const caret = { start: 5, end: 13 }
    const hypothesis = spliceDictationText('keep original tail', 'hi', caret)
    const retracted = spliceDictationText('keep original tail', '', caret)

    expect(hypothesis.value).toBe('keep hi tail')
    expect(mapSelectionThroughWrite({ start: 8, end: 12 }, 5, hypothesis, retracted)).toEqual({
      start: 14, end: 18,
    })
  })

  it('includes a changed trailing separator when a hypothesis retracts', () => {
    const caret = { start: 5, end: 5 }
    const hypothesis = spliceDictationText('keep tail', 'hi', caret)
    const retracted = spliceDictationText('keep tail', '', caret)

    expect(hypothesis).toEqual({ value: 'keep hi tail', caret: 7, replacementEnd: 8 })
    expect(mapSelectionThroughWrite({ start: 8, end: 12 }, 5, hypothesis, retracted)).toEqual({
      start: 5, end: 9,
    })
  })
})
