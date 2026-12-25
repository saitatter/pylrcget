# Lyrics providers

LRCLIB searches use the lightweight `/api/v2/search` endpoint. Search results
show lyrics availability without downloading every result's lyrics; the selected
record is loaded in the background through `/api/get/{id}`. Older instances
automatically fall back to `/api/search` when v2 is unavailable. Rate limits,
server errors and network failures do not trigger fallback; request pacing and
`Retry-After` handling apply to both API versions.

In **Settings > Lyrics > Providers > LRCLIB**, adjust **Request interval** to
pace requests across workers (default: one second). Rate-limited lookups honor
the server's Retry-After delay and retry automatically. Increase the interval
if your LRCLIB instance still limits requests; zero disables the regular pause.

| Provider | Default | Notes |
|---|:---:|---|
| LRCLIB | Yes | Download, search, and publish support. |
| Musixmatch | No | Website transport needs no key; official API accepts a user-provided key. |

Enable and order providers in `Settings -> Lyrics -> Providers`. Provider
matching uses artist, title, album, duration, and version metadata. Full
transport limitations are documented in
[MULTI_PROVIDER_MUSIXMATCH.md](MULTI_PROVIDER_MUSIXMATCH.md).

A disabled provider is never used as an automatic fallback. When enough lyrics
already exist on the same album, language detection can reject a confidently
mismatched provider result instead of saving it.
