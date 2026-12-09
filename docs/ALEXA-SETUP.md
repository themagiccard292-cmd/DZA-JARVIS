# Alexa setup: installing and testing the JARVIS skill on Dean's Echo

Cost: **free**. You need an Amazon developer account (free, same email as the Amazon account the Echo uses) and a free tunnel so Amazon can reach the JARVIS gateway on Dean's PC. No hosting bill, no AI key.

How it works: Alexa does the listening and the talking. For each thing you say, Amazon sends a signed request over HTTPS to `https://<your-pc>.ts.net/alexa`. JARVIS checks Amazon's signature, that it is *your* skill, and that the Alexa account is one you approved, then answers within Alexa's 8-second limit. Long jobs are queued and answered immediately with a task number; ask "status" later.

Plan about 30 minutes the first time. Amazon moves buttons around, so names below may differ slightly.

## 1. Start JARVIS and check it

```bash
jarvis run          # or: systemctl --user start jarvis
```

## 2. Give Amazon a public HTTPS address (Tailscale Funnel, free)

1. Install Tailscale for your distribution ([tailscale.com/download/linux](https://tailscale.com/download/linux)) and sign in with `sudo tailscale up`. In the Tailscale admin console, under **DNS**, turn on **MagicDNS** and **HTTPS Certificates**.
2. Let your normal user manage Tailscale (Tailscale otherwise only lets root change its settings, [details](https://tailscale.com/docs/reference/troubleshooting/linux/linux-operator-permission)), then turn Funnel on for JARVIS's public port:

   ```bash
   sudo tailscale set --operator=$USER
   tailscale funnel --bg 8766
   tailscale funnel status
   ```

   If it says Funnel isn't available / the `funnel` attribute is not set, that is a tailnet policy switch, not a command problem: the first `funnel` run prints a link to enable it, or add the `funnel` node attribute in the admin console's access controls. `status` prints your address, like `https://my-pc.tail1234.ts.net`. Funnel serves HTTPS on port 443, which Alexa requires, with a certificate Amazon trusts. See [Tailscale's Funnel reference](https://tailscale.com/docs/reference/tailscale-cli/funnel).
3. Check from your phone (off Wi-Fi) or `curl`: `curl https://my-pc.tail1234.ts.net/healthz` should answer, and `curl -i https://my-pc.tail1234.ts.net/api/state` must give "not found". Only `/alexa`, `/bridge/v1/*` and `/healthz` exist on this port; the control interface stays on 127.0.0.1:8765 and is never exposed.

JARVIS → Settings → Amazon Alexa also shows this address once Tailscale is logged in.

*Alternative:* `cloudflared tunnel --url http://127.0.0.1:8766` gives a temporary `trycloudflare.com` address that changes every time you restart it, so you would have to update the skill endpoint each time. Not recommended, and not tested here.

To stop exposing JARVIS at any time: `tailscale funnel reset`. (If JARVIS isn't running, Funnel just returns an error; nothing is exposed that isn't JARVIS's own gateway.)

## 3. Create the skill

1. Go to <https://developer.amazon.com/alexa/console/ask> and sign in.
2. **Create Skill** → name **JARVIS** → locale **English (US)** → type **Custom** → hosting **Provision your own** → template **Start from scratch** → Create.
3. **Build → Interaction Model → JSON Editor.** Replace everything with the contents of `alexa-skill/skill-package/interactionModels/custom/en-US.json` from this repository. **Save**, then **Build Model**. It must say the build succeeded.
4. **Build → Endpoint.** Choose **HTTPS**. In *Default Region* paste `https://dean-pc.tail1234.ts.net/alexa` (your address from step 2 plus `/alexa`). Under the certificate type choose **My development endpoint has a certificate from a trusted certificate authority**. **Save Endpoints.**
5. Copy the **Skill ID** shown at the top of the Endpoint page (`amzn1.ask.skill.…`).

**About the name "jarvis".** The model uses the invocation name `jarvis`. Amazon's published rules ask for distinctive names and warn about overly generic single words; development skills are the least strict, but I could not confirm in advance whether the console accepts a one-word name. If it refuses it, or Alexa often opens something else, change the invocation name to `my jarvis` in the JSON editor (and `alexa_invocation` in Settings), rebuild, and say "Alexa, ask my jarvis …". See Amazon's [invocation name guidance](https://developer.amazon.com/en-US/docs/alexa/custom-skills/choose-the-invocation-name-for-a-custom-skill.html).

## 4. Tell JARVIS which skill is allowed

JARVIS → **Settings** → **alexa skill ids** → paste the Skill ID on its own line → **Save settings**. (Or put it in `config.json` as `"alexa_skill_ids": ["amzn1.ask.skill…"]`.)

Until a skill ID is set, JARVIS **rejects every Alexa request**. Requests for any other skill are rejected too.

## 5. Test it

**In the console:** open the **Test** tab, switch testing on (*Development*), and type or say: `ask jarvis how is my computer`.

**On the Echo:** the skill is available to Echo devices on the same Amazon account while it is in development. Say:

- "Alexa, open jarvis" then "how is my computer"
- "Alexa, ask jarvis to open spotify"
- "Alexa, ask jarvis for the server status"

**First request:** Alexa will say the account isn't linked yet. That is the intended safety check. In JARVIS go to **Settings → Alexa accounts**, press **Approve** on the account that appeared, and try again. If both the simulator and the Echo show up, approve only the ones you recognise.

## 6. What to say

| You say | What happens |
|---|---|
| "how is my computer" / "system status" / "diagnose my computer" | answered straight away |
| "minecraft status", "server status" | queued for Server Manager; JARVIS tells you honestly whether it is connected |
| "restart minecraft" | **needs approval** (see below) |
| "take a screenshot" | saved on the PC |
| "status" / "status of task 3" | where a queued task stands |
| "cancel task 3" | cancels it if it hasn't started |
| "emergency stop" | halts everything; only the desktop can reset it |
| "to *anything else*" | goes to the command parser, then Codex if signed in; a Codex plan is read back and needs a spoken "yes" |

## 7. Sensitive actions: the spoken code

Anything sensitive (restart a server, install software, close a program) is held until you prove you are at the PC:

1. JARVIS says it needs a code, and an approval banner with a **four-digit code** appears on the desktop. The code is never spoken by Alexa.
2. Say **"confirm 4 8 1 9"** (your digits), or just click **Approve** on the desktop.

The code works once, only for that task, expires after 2 minutes, and five wrong attempts lock spoken approval for 5 minutes. **Alexa can never run shell commands, touch files, use mouse/keyboard, or approve a destructive action.** Those are refused outright.

## Troubleshooting

| Symptom | Check |
|---|---|
| "There was a problem with the requested skill's response" | JARVIS isn't running (`systemctl --user status jarvis`), Funnel is off (`tailscale funnel status`), or the endpoint path lacks `/alexa` |
| Alexa says the account isn't linked | approve it in Settings → Alexa accounts |
| Nothing arrives; Settings → Logs shows `alexa.request refused` | skill ID not set or mistyped; look at the audit detail |
| Console says it can't reach the endpoint | certificate type must be *trusted CA*; the URL must be `https` on port 443 |
| Works in the console but the Echo ignores it | the Echo must use the same Amazon account as the developer account |

JARVIS → Logs → Audit log records every Alexa request (the account appears only as a short fingerprint, not the full id).

## Optional: deploy with ASK CLI

`alexa-skill/skill-package/` is a complete skill package (`skill.json` plus the interaction model). Replace `REPLACE-WITH-YOUR-HOST.ts.net` in `skill.json`, install the ASK CLI (`npm install -g ask-cli`), run `ask configure`, then `ask deploy` from `alexa-skill/`. This path was not tested here; the console steps above are the supported route.

## Account linking (not used)

Alexa's built-in voice PIN confirmation requires account linking (OAuth). JARVIS uses the desktop code instead, which needs no extra service. Account linking is a possible later upgrade.
