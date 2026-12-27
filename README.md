# ClauseClaus · Renewal Radar

Cobalt/white/coral radar departure-board UI, 4 compact sheets (Dossier / Verdict / Letter / Box), animated original Santa Claus radar operator + flying sleigh (SVG, reduced-motion respected). 🎅📜

**Your personal agent reads the contracts in your Box before they auto-renew and bite.**

Built for [Fly.io Hack-mas 2026](https://fly.io/hackmas/) — target: **Best Box ($1,500)**.

**Live demo:** https://clauseclaus-canmc.sprites.app/ — Guide sheet + Santa coach tutorial in-web (Dossier → Verdict → Letter → Box), Box connector attached, round-trip verified (report + letter filed back to Box).
Runs on a Fly.io Sprite and reaches Box only through the **Sprites connector gateway**:
the Box token is stored by Sprites and attached outside the Sprite, so no credential
ever lives on the agent's disk. That is the whole point: you can hand an agent your
contracts without handing it your keys.

![ClauseClaus](screenshots/desktop.png)

## What it does

1. **Reads** a contract — paste text, try a fictional sample, or pull a file straight
   from your Box (`GET /2.0/files/{id}/content` via the gateway).
2. **Finds the trap** — auto-renewal, notice period, price-hike rights,
   early-termination fees, minimum-term lock-in — each quoted as evidence.
3. **Computes the cancel-by date** = renewal date − notice period, with a
   today → cancel-by → renewal timeline and an explainable 0–100 risk score
   (TRAPPED / WATCH IT / MANAGEABLE / FRIENDLY).
4. **Writes the exit** — a ready-to-send non-renewal letter citing the exact
   clause dates.
5. **Files it back to Box** — report (`.md`) + letter (`.txt`) uploaded through
   the connector (`POST upload/files/content`, attributes before file, per the
   Box gateway path), so the paper trail lives next to the contract.

## Why Box is the product, not a checkbox

Contracts already live in Box. ClauseClaus's loop is Box → Sprite → Box:
list folder, download contract, upload report + letter. Remove Box and there is
no agent — just a paste box. The connector also solves the trust problem:
a contract-reading agent is exactly the agent you do **not** want holding a
raw Box token, and with Sprites it never does.

## Run locally

```bash
python3 app.py            # http://localhost:8080  (stdlib only, no pip)
python3 -m unittest       # 9 tests: analyzer + Box gateway paths (mocked) + tutorial
```

Without `BOX_GATEWAY_URL` the UI runs in honest demo mode and says so;
Box buttons return a clear "connect the Box connector first" error, never a fake success.

## Run on a Sprite

See [DEPLOY.md](DEPLOY.md). Short version: create a Sprite, attach the Box
connector in the dashboard (OAuth approval is yours), then:

```bash
fly sprites connectors find -s clauseclaus box   # gateway URL for this Sprite
fly sprites services register -s clauseclaus http --port 8080 \
  --cwd /home/sprite/clauseclaus --env PORT=8080 \
  --env BOX_GATEWAY_URL=http://sprite.internal/v1/gateway/box/<connection_id> \
  -- python3 app.py
fly sprites config update -s clauseclaus --url-auth public
```

## Honest limits

- Analysis is deterministic clause extraction (regex + date math), not an LLM
  and not legal advice. It quotes its evidence so you can check every claim.
- Text contracts only (`.txt`/`.md`); PDF/DOCX extraction is future work.
- Sample contracts are fictional.

MIT. Built during Hack-mas week, Dec 2026.
