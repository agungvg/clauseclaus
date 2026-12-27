# Deploy ClauseClaus to a Sprite — exact steps

Account: **agung-premana** ($1 welcome credit, no card). Deadline: **2 Jan 2027 14:59 WIB**
(midnight PST 1 Jan). Budget guard: one small Sprite, idle-sleep on, check spend after
creation; do NOT add a card, do NOT upgrade to the $5/mo plan.

## Steps only Lyso / parent browser can do (auth + OAuth)

1. Sign in at fly.io as agung-premana (email agungpermana2222@gmail.com, code by email).
2. Create ONE Sprite named `clauseclaus` (dashboard or `fly sprites create -o <org> clauseclaus --skip-console`).
   - If anything asks for a card/payment → STOP, report, do not enter.
3. Dashboard → organization → **Connectors → Add connection → Box** → approve Box OAuth
   (Lyso's hand; creates/uses his Box account). Grant the `clauseclaus` Sprite access
   (deny-by-default policy). Note: connector can reach the whole Box account, not one
   folder — use a fresh/empty Box account for the demo.
4. Copy this folder (`app.py` only is enough) into the Sprite at `/home/sprite/clauseclaus/`.
5. Inside Sprite: `sprite-env connectors find box` → copy gateway URL.
6. Register service + public URL:
   ```bash
   fly sprites services register -s clauseclaus http --port 8080 \
     --cwd /home/sprite/clauseclaus --env PORT=8080 \
     --env BOX_GATEWAY_URL=http://sprite.internal/v1/gateway/box/<connection_id> \
     -- python3 app.py
   fly sprites config update -s clauseclaus --url-auth public
   ```
   (Sprites 1 gateway instead: `https://api.sprites.dev/v1/gateway/box/<connection_id>`.)
7. Verify live: open the `*.sprites.app` URL → badge says "Box connector: attached" →
   List Box root → upload a sample contract file to Box first if empty → analyze it →
   "File report + letter to Box" → confirm both files appear in Box with ids.
8. Screenshot that live proof for the X post. Then submit (Lyso tap): X post tag
   @flydotio + Google Form with code link + demo link + 1–2 sentences.

## Local proof already done (27 Dec 2026)

- `python3 -m unittest` → 7/7 PASS (analyzer verdicts/dates; Box list/download/upload
  gateway paths with mocked gateway; attributes-before-file; no Authorization header).
- Live local server + screenshots: `screenshots/desktop.png`, `screenshots/phone.png`.
- NOT yet done: real Sprite creation, real Box OAuth, live Box round-trip — all gated
  on the auth/OAuth steps above. No flyctl auth exists on the build VM.
