<!-- doc-class: living -->
# ADR 0009 — Trust boundary of the local HTTP API

- Status: Accepted

## Context
- yt-dlp has no machine-readable list of trusted hosts. `--list-extractors` prints extractor names, not hosts; there is no `--list-hosts` flag or JSON host table; hosts live only in `_VALID_URL` regexes of extractor sources, often path/embed patterns rather than plain hostnames, and the `generic` extractor matches any `http(s)` URL. The set of yt-dlp-supported hosts is therefore open: a host allow-list is either "all hosts" (zero SSRF value) or a hand-maintained subset that narrows functionality. yt-dlp is also an external binary in `bin/`, not a Python dependency, and media downloads go to CDN/redirect hosts chosen by the extractor, which an intake allow-list cannot restrict.
- The server listens only on `127.0.0.1:5000` (`main.py`, `server/app.py`); there is no TLS or authentication.
- The only built-in client is the side-loaded extension (`extension/chrome/background.js`, byte-identical to the Firefox copy; `manifest.json` has `host_permissions` `http://127.0.0.1:5000/*`); requests come from the background worker with Origin `chrome-extension://<id>` / `moz-extension://<uuid>`. The context menu is global (any link/page), and non-YouTube links go to the yt-dlp generic extractor.
- `_is_allowed_origin()` granted CORS to extension prefixes and four YouTube origins, while `/download` checked only the scheme and a non-empty host. Boundaries: an extension with host permission bypasses CORS (Origin is not an authentication boundary); a local process of the same user talks to 127.0.0.1 directly; the extension has no options UI/storage, Firefox is a temporary add-on (new origin after reload), and Chrome is unpacked without a fixed ID.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Per-install token: server generation/storage, `X-Riptheca-Token`, options page + storage + pairing in the extension | Blocks foreign extensions and pages, but adds pairing UX for a temporary add-on, an options page, a permission and a config key; a local process can still read the token file; breaks the zero-friction flow |
| 2 | Static token literal in the server and `background.js` | Security theatre: the literal is in the sources/bundle, any caller can repeat it; no boundary |
| 3 | Explicit trust policy + narrow CORS to extension origins; `/download` still accepts any `http(s)` | Web pages (including YouTube) cannot submit tasks; yt-dlp functionality is not narrowed; foreign extensions and local processes remain inside the documented boundary; the residual SSRF primitive for in-boundary callers is described |
| 4 | YT-family host allow-list (`youtube.com`/`*.youtube.com`/`youtu.be`/`youtube-nocookie.com`) | Closes fetching arbitrary hosts but narrows functionality to YT-only: breaks generic links from the global context menu; the list is manual, not from yt-dlp |
| 5 | Manual allow-list of YT + N popular media hosts | Arbitrary list, permanent support, still rejects valid hosts; does not cover redirects/CDN; does not address the essence |
| 6 | Intake blocklist of private/loopback/link-local IP literals | Partial (DNS rebinding, redirects, generic); adds a DNS lookup to the request path; breaks LAN/self-hosted media; web callers are already cut off by CORS |

## Decision
Option 3. After removing the YouTube origins from CORS, the only callers of `/download` are the extension and local processes of the same user — already inside the local trust boundary. A host allow-list does not move that boundary but cuts working functionality (yt-dlp generic links), and yt-dlp has no authoritative host list. Specifically:
- CORS allowlist = only the prefixes `chrome-extension://` / `moz-extension://`; the YouTube origins are no longer allowed, `Vary: Origin` stays (`server/routes.py`).
- `/download` validation stays scheme + non-empty host; no host allow-list and no config key.
- The explicit trust policy is recorded in `docs/ARCHITECTURE.md` (HTTP seam), `docs/DESIGN.md` (extension ↔ server) and `docs/PROJECT_RULES.md`: the server is loopback-only, single-user, without TLS/authentication; trusted clients are the extension (extension origins) and local processes of the same user; web pages, including YouTube, get no CORS grant; extensions with loopback host permission are inside the local trust boundary (CORS does not stop them); `/download` accepts any `http(s)` URL because the set of supported yt-dlp hosts is open (generic extractor), and the API is an SSRF primitive for in-boundary callers — an accepted, documented risk. Revisit if the extension is distributed with a fixed ID, the server leaves loopback, or the host is shared.

## Rejected
- Option 1: expensive and requires pairing UI for a temporary Firefox add-on; protects only from browser callers, not from processes of the same user, while the boundary is documented anyway.
- Option 2: a token next to the client is readable by any caller; a transport contract without a boundary.
- Option 4: narrows functionality to YT-only; yt-dlp has no open trusted-host list; an intake allow-list still does not restrict redirect/CDN requests.
- Option 5: a manual list is arbitrary, needs permanent support and still cuts valid hosts.
- Option 6: gives a false sense of protection (DNS rebinding, redirects, generic extractor), adds a DNS request to the request path, breaks LAN/self-hosted media; web callers are already cut off by CORS.

## Consequences
- Functionality is not narrowed: any link yt-dlp can fetch keeps working; web pages (including YouTube) cannot submit tasks or read `/status`; the trust contract is explicit and testable; extension files do not change.
- CORS tests that pinned YouTube origins move to extension origins.
- The documentation explicitly describes the residual risk (an in-boundary caller can use `/download` as an SSRF/enqueue primitive).
