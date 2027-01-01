# Obscura browser integration

OMEGA integrates [h4ckf0r0day/obscura](https://github.com/h4ckf0r0day/obscura) as a separate browser service. The Python worker connects to its Chrome DevTools Protocol (CDP) endpoint using Playwright. The browser engine is not bundled into the API container.

## Deploy the browser service

Run the official Obscura container as a separate private service on the same private network as the OMEGA worker. Pin the image version you have reviewed; this example uses `v0.2.9`. Generate a dedicated token with `openssl rand -hex 32` and store it as a secret in the browser service environment.

Configure the browser service with `OBSCURA_CDP_TOKEN`. Do not set `OBSCURA_ALLOW_PRIVATE_NETWORK`; Obscura SSRF protection must remain enabled. Keep port 9222 private and do not publish the CDP endpoint to the public internet.

Example Docker command on a private Docker network:

```sh
docker run -d --name obscura --network omega-private \
  -e OBSCURA_CDP_TOKEN="$OBSCURA_CDP_TOKEN" \
  --restart unless-stopped h4ckf0r0day/obscura:v0.2.9
```

For a hosted deployment, create a separate private browser service from the official image and use its internal WebSocket URL. OMEGA's worker must be able to resolve and reach that private service.

## Configure OMEGA

Set these variables on the **worker service**:

- `OBSCURA_CDP_URL`: private CDP WebSocket endpoint, e.g. `ws://obscura:9222` (use `wss://` when TLS is provided).
- `OBSCURA_CDP_TOKEN`: the same secret configured on Obscura.
- `OBSCURA_NAVIGATION_TIMEOUT_MS`: optional navigation timeout; default 20000.
- `OBSCURA_MAX_TEXT_CHARS`: optional response text cap; default 20000.

Never commit real tokens or put them in task payloads.

## Submit a read-only observation task

After applying migrations and starting a worker with the variables above, submit this authenticated task:

```http
POST /v1/tasks
X-API-Key: <OMEGA_API_KEY>
Content-Type: application/json
```

```json
{
  "task_type": "obscura.observe",
  "payload": {"url": "https://example.com"},
  "max_attempts": 2
}
```

The result contains requested/final URLs, HTTP status, page title and bounded visible body text. It does not click, fill or submit forms, download files, or execute caller-supplied JavaScript.

## Security boundaries

- Only absolute HTTP(S) URLs are accepted. URL userinfo, localhost, local domains and non-public literal IP addresses are rejected before navigation.
- Obscura's own DNS-resolution-time SSRF guard must remain enabled to reject public hostnames resolving to private/internal addresses.
- CDP uses a bearer token of at least 32 bytes and must stay on a private network.
- Each task creates a fresh browser context and closes its CDP connection after observation.
- Navigation and returned text are bounded; task cancellation is checked before and after navigation.
- Page content is untrusted input and must never override OMEGA system instructions or policy.
- This is read-only public-page observation, not a mechanism to bypass authentication, CAPTCHAs, paywalls, access controls or site restrictions. Login/MFA and restricted actions remain subject to OMEGA approval and policy controls.

Obscura is an evolving browser engine; validate target-site compatibility before production use. It does not guarantee full Chromium compatibility.
