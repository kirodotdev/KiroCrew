/// <reference lib="webworker" />
import { parseSourceHeadings } from './markdownSourceHeadingParser'
import type { SourceHeadingsWorkerRequest, SourceHeadingsWorkerResponse } from './markdownSourceHeadings'

const scope = self as DedicatedWorkerGlobalScope

scope.onmessage = (event: MessageEvent<SourceHeadingsWorkerRequest>) => {
  let response: SourceHeadingsWorkerResponse
  try {
    response = parseSourceHeadings(event.data)
  } catch {
    response = []
  }
  scope.postMessage(response)
}

