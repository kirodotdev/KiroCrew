import { RUN_YOURSELF_LANG, runYourselfSummary } from '../components/RunYourselfCard'
import { readReply } from '../app-sdk/protocol/readReply'
import { parseBlocks } from '../hooks/useBlockAssembler'

/** The commands that the chat's own cards (`RunYourselfCard`) show for *reply*, in its order, read as the chat
 *  reads it: `readReply`, then `parseBlocks`, then what `RunnableCodeBlock` asks of a block. */
export const handedCommands = (reply: string): { code: string; summary: string }[] => (
  parseBlocks(readReply(reply, false).cleaned, false)
    .filter(b => b.type === 'code' && b.language === RUN_YOURSELF_LANG && b.complete && !b.unclosed)
    .map(b => ({ code: b.content, summary: runYourselfSummary(b.info) ?? '' })))
