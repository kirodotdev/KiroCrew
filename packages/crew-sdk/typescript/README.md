# @aws/kiro-crew

The TypeScript client for the Crew API of a Kiro Crew: the HTTP API that apps
call to list a Kiro Crew's models, run turns on it and read its events.

## Preview

The Crew API is a preview, and so is this client. Names, fields and behaviour
may change between releases without notice. The client covers the operations
the gateway serves today.

## Install

Releases go to the `preview` dist-tag while the Crew API is a preview, so name
it when you install:

```bash
npm i @aws/kiro-crew@preview
```

Node.js 20 or newer. The package is an ES module.

## Use

```ts
import { createCrew, listModels, unwrap } from '@aws/kiro-crew';

const crew = createCrew({ baseUrl: 'http://127.0.0.1:5476', token });
const models = unwrap(await listModels({ client: crew.client }));

for await (const event of crew.streamResponse({ model: 'agent', input: 'hello' })) {
  console.log(event.type);
}
```

`token` is a Bearer credential for that Kiro Crew, as a string or a function
that returns one. Each operation is one function that returns
`{ data, error, response }`. `unwrap` gives the data or throws a
`CrewApiError` with the status, the Crew API error code, the request id and
`Retry-After`. `streamResponse` sends its request once and never retries it,
because a second `POST /v1/responses` runs a second turn.

## Source

The source, the OpenAPI it is generated from and the issue tracker are in
[kirodotdev/KiroCrew](https://github.com/kirodotdev/KiroCrew/tree/main/packages/crew-sdk).
