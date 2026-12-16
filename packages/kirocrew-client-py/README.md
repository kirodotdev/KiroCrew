# kirocrew-client

Python clients for a Kiro Crew gateway:

- the Crew API client (`Crew`, `AsyncCrew`), for apps that call a Kiro Crew
  over the Crew API;
- the App Kit client (`KiroCrewClient`), for apps installed in the Kiro Crew
  dashboard.

## Preview

The Crew API is a preview, and so is this client. Names, fields and behaviour
may change between releases without notice.

## Install

Releases are pre-releases. Pin the version, so pip takes the pre-release of
this package only:

```bash
pip install kirocrew-client==1.0.0a1
```

Python 3.10 or newer.

## Use

```python
from kirocrew_client import Crew, api

with Crew("http://127.0.0.1:5476", token=my_token) as crew:
    for model in api.list_models(crew).data:
        print(model.id)
```

`api` holds one function per Crew API operation, `aio` the same functions for
asyncio, and `models` the request and response types.
