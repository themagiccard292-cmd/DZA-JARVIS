// End-to-end UI test: node ui.js <baseUrl> <token> <outDir> <fakeMicWav|none>
const { chromium } = require("playwright");
const [base, token, out, wav] = process.argv.slice(2);
let failures = 0;
const ok = (c, m) => { console.log(`${c ? "PASS" : "FAIL"} ${m}`); if (!c) failures++; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const args = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"];
  if (wav !== "none") args.push(`--use-file-for-fake-audio-capture=${wav}`);
  const browser = await chromium.launch({ args });
  const ctx = await browser.newContext({ viewport: { width: 1500, height: 940 }, deviceScaleFactor: 1, permissions: ["microphone"] });
  const page = await ctx.newPage();
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("dialog", (d) => d.accept());
  const T = 15000;

  // --- sign-in: wrong token first, then the fragment flow
  const bad = await ctx.newPage();
  await bad.goto(`${base}/#token=wrong`);
  await bad.waitForSelector("#login:not([hidden])", { timeout: T });
  ok(true, "wrong token is rejected and shows the sign-in form");
  await bad.close();

  await page.goto(`${base}/#token=${token}`);
  await page.waitForSelector("#app:not([hidden])", { timeout: T });
  ok(!page.url().includes("token"), "token removed from the address bar");
  await page.waitForSelector("#chips .chip", { timeout: T });
  ok((await page.textContent("#chips")).includes("Rules brain"), "status chips render");
  await page.waitForFunction(() => document.getElementById("conn").textContent === "connected", null, { timeout: T });
  ok(true, "live event socket connected");
  await page.waitForSelector("#stats .stat", { timeout: T });
  ok((await page.textContent("#stats")).includes("CPU"), "live stats render");
  await page.screenshot({ path: `${out}/console.png` });

  // --- typed command
  await page.fill("#cmd", "system status");
  await page.press("#cmd", "Enter");
  await page.waitForSelector(".msg.jarvis", { timeout: T });
  const reply = await page.textContent(".msg.jarvis:last-child");
  ok(/CPU|memory|running/i.test(reply), `command reply is real system status: "${reply.slice(0, 70)}"`);

  // --- hostile text is never parsed as HTML
  await page.fill("#cmd", "<img src=x onerror=window.__pwned=1>");
  await page.press("#cmd", "Enter");
  await sleep(1500);
  ok(!(await page.evaluate(() => window.__pwned)), "HTML in a command is not executed");
  ok((await page.textContent("#convo")).includes("<img src=x"), "…and is shown as literal text");

  // --- approval flow
  await page.click('[data-view="tasks"]');
  await page.selectOption("#tf-action", "app.close");
  await page.fill("#tf-params", '{"name":"notepad"}');
  await page.click("#task-form button[type=submit]");
  await page.waitForSelector("#approvals:not([hidden])", { timeout: T });
  const banner = await page.textContent("#approvals");
  ok(/needs your approval/.test(banner) && /app\.close/.test(banner), "sensitive action raises an approval banner");
  await page.screenshot({ path: `${out}/approval.png` });
  await page.click("#approvals .btn.danger");
  await page.waitForSelector("#approvals", { state: "hidden", timeout: T });
  ok(true, "denying clears the banner");
  await page.waitForFunction(() => /denied|cancelled|failed/i.test(document.getElementById("task-table").textContent), null, { timeout: T });
  ok(true, "task table shows the denied task");
  await page.click("#task-table tbody tr:first-child .btn.small");
  await page.waitForSelector("dialog[open] .mono-list .ln", { timeout: T });
  ok(true, "task details show the audit trail");
  await page.keyboard.press("Escape");

  // --- emergency stop
  await page.click('[data-view="console"]');
  await page.click("#estop");
  await page.waitForSelector("#estop-banner:not([hidden])", { timeout: T });
  ok((await page.textContent("#estop")).includes("STOPPED"), "emergency stop engages");
  await page.screenshot({ path: `${out}/estop.png` });
  await page.fill("#cmd", "open notepad");
  await page.press("#cmd", "Enter");
  await page.waitForFunction(() => /stop/i.test([...document.querySelectorAll(".msg.jarvis")].pop()?.textContent || ""), null, { timeout: T });
  ok(true, "commands are refused while stopped");
  await page.click("#estop-reset");
  await page.waitForSelector("#estop-banner", { state: "hidden", timeout: T });
  ok(true, "desktop reset clears the stop");

  // --- computers
  await page.click('[data-view="computers"]');
  await page.waitForSelector("#local-detail .kv", { timeout: T });
  ok((await page.textContent("#pubkey")).startsWith("ssh-"), "shows JARVIS's SSH public key");
  await page.fill("#df-name", "homeserver"); await page.fill("#df-host", "10.9.9.9"); await page.fill("#df-user", "dean");
  await page.click("#device-form button[type=submit]");
  await page.waitForFunction(() => document.getElementById("devices").textContent.includes("not trusted yet"), null, { timeout: T });
  ok(true, "new computer starts untrusted");
  await page.screenshot({ path: `${out}/computers.png` });
  await page.click("#devices .btn.danger");
  await page.waitForFunction(() => !document.getElementById("devices").textContent.includes("homeserver"), null, { timeout: T });
  ok(true, "computer can be removed");

  // --- Server Manager
  await page.click('[data-view="servers"]');
  await page.waitForSelector("#sm-status .badge", { timeout: T });
  ok((await page.textContent("#sm-status")).includes("never checked in"), "Server Manager shown as not linked (not faked online)");
  await page.selectOption("#sm-action", "server.status");
  await page.click("#sm-form button[type=submit]");
  await page.waitForFunction(() => document.getElementById("sm-requests").textContent.includes("server.status"), null, { timeout: T });
  ok(true, "request queued for Server Manager");
  await page.selectOption("#sm-action", "minecraft.status");
  await page.click("#sm-form button[type=submit]");
  await page.waitForFunction(() => document.getElementById("sm-requests").textContent.includes("minecraft.status"), null, { timeout: T });
  ok(true, "Minecraft request queued from the dropdown (queue key minecraft.status)");
  await page.click("#ho-export");
  await page.waitForFunction(() => document.getElementById("ho-text").value.length > 20, null, { timeout: T });
  ok(true, "hand-off packet exported");
  await page.fill("#tk-name", "dot"); await page.click("#token-form button[type=submit]");
  await page.waitForSelector("#token-once:not([hidden])", { timeout: T });
  const shown = await page.textContent("#token-once");
  ok(shown.includes("Shown once"), "token shown once");
  await page.screenshot({ path: `${out}/servers.png` });

  // --- automations
  await page.click('[data-view="automations"]');
  await page.fill("#af-name", "Heartbeat"); await page.fill("#af-when", "every 30m"); await page.selectOption("#af-action", "system.status");
  await page.click("#auto-form button[type=submit]");
  await page.waitForFunction(() => document.getElementById("auto-table").textContent.includes("Heartbeat"), null, { timeout: T });
  ok(true, "automation created");
  await page.fill("#af-name", "Broken"); await page.fill("#af-when", "whenever");
  await page.click("#auto-form button[type=submit]");
  await page.waitForSelector(".toast.bad", { timeout: T });
  ok(true, "invalid schedule is explained, not accepted");
  await page.click("#auto-table .btn.small:has-text('Run now')");
  await page.waitForFunction(() => /system\.status|ok|completed|queued/i.test(document.getElementById("auto-table").textContent), null, { timeout: T });

  // --- logs
  await page.click('[data-view="logs"]');
  await page.waitForSelector("#audit .ln", { timeout: T });
  await page.click("#verify-audit");
  await page.waitForFunction(() => document.getElementById("verify-out").textContent.includes("Intact"), null, { timeout: T });
  ok(true, "audit chain verifies from the UI");
  await page.screenshot({ path: `${out}/logs.png` });

  // --- settings / honest capability list
  await page.click('[data-view="settings"]');
  await page.waitForSelector("#caps .cap", { timeout: T });
  const caps = await page.textContent("#caps");
  ok(/ChatGPT understanding/.test(caps) && /not signed in/.test(caps), "Codex shown as not signed in (not faked)");
  ok(/Alexa skill/.test(caps) && /not set up/.test(caps), "Alexa shown as not set up");
  await page.screenshot({ path: `${out}/settings.png`, fullPage: true });
  await page.check('[data-k="wake_word_enabled"]');
  await page.click("#settings-form button[type=submit]");
  await page.waitForFunction(() => document.querySelector('[data-k="wake_word_enabled"]')?.checked, null, { timeout: T });
  ok(true, "settings save (wake word on)");

  // --- browser microphone -> server speech recognition (synthetic mic fed with synthesized speech)
  if (wav !== "none") {
    await page.click('[data-view="console"]');
    await page.waitForFunction(() => !document.getElementById("mic-live").disabled, null, { timeout: T });
    await page.check("#mic-live");
    try {
      await page.waitForFunction(() => /system status/i.test(document.getElementById("convo").textContent) && document.querySelectorAll(".msg.you small").length && [...document.querySelectorAll(".msg.you small")].some((s) => s.textContent.startsWith("voice")), null, { timeout: 60000 });
      ok(true, "spoken “Hey JARVIS, system status” through the browser mic was recognised and answered");
    } catch { ok(false, "browser mic -> wake word -> command did not complete in 60s"); }
    await page.screenshot({ path: `${out}/voice.png` });
    await page.uncheck("#mic-live");
  }

  // --- responsive
  await page.setViewportSize({ width: 390, height: 800 });
  await page.screenshot({ path: `${out}/mobile.png` });
  ok(await page.evaluate(() => document.documentElement.scrollWidth <= 392), "no horizontal overflow on a narrow window");

  const real = errors.filter((e) => !/favicon|status of 400/.test(e));   // the 400 is the invalid schedule the test submits on purpose
  ok(real.length === 0, `no browser console errors${real.length ? ": " + real.join(" | ") : ""}`);
  await browser.close();
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error("CRASH", e); process.exit(2); });
