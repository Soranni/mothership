// Makes the pictures in docs/img with Playwright (any recent version; CHROME may name a browser).
//   node docs/img/src/capture.cjs crew            docs/img/crew.png from crew.html
//   node docs/img/src/capture.cjs panel           docs/img/ship-panel.png: shop's panel in the demo
//   node docs/img/src/capture.cjs frames <dir>    one loop of the demo (190 s of story at speed 3),
//                                                 15 frames a second at twice the size, into <dir>
// panel and frames need `./mothership demo --speed 3` running (port 7374); then
//   python3 docs/img/src/anim.py <dir> docs/img/ship.avif
const path = require("path");
const { chromium } = require("playwright");
const IMG = path.join(__dirname, "..");
const DEMO = "http://127.0.0.1:7374/";

(async () => {
  const [what, dir] = process.argv.slice(2);
  const browser = await chromium.launch(process.env.CHROME ? {executablePath: process.env.CHROME} : {});
  if (what === "crew") {
    const page = await browser.newPage({viewport: {width: 760, height: 600}, deviceScaleFactor: 2});
    await page.goto("file://" + path.join(__dirname, "crew.html"));
    await page.locator("#sheet").screenshot({path: path.join(IMG, "crew.png")});
  } else if (what === "panel") {
    const page = await browser.newPage({viewport: {width: 1320, height: 930}});
    await page.goto(DEMO); await page.waitForTimeout(3000);
    await page.click('g[data-kind="ship"][data-id="shop"]'); await page.waitForTimeout(1200);
    const box = await page.locator("#card").boundingBox();
    await page.screenshot({path: path.join(IMG, "ship-panel.png"), clip: {...box, height: Math.min(box.height, 815)}});
  } else if (what === "frames" && dir) {
    // Screenshots are too slow at twice the size, so Chrome's screencast streams every repaint
    // and the frame on screen at each 1/15 s is kept. The screencast ignores deviceScaleFactor,
    // so the page is zoomed instead: the layout of 1320 by 930, drawn at twice the pixels.
    const fs = require("fs");
    const page = await browser.newPage({viewport: {width: 2640, height: 1860}});
    await page.addInitScript(() => document.addEventListener("DOMContentLoaded", () => { document.documentElement.style.zoom = 2; }));
    await page.goto(DEMO); await page.waitForTimeout(3000);
    const cdp = await page.context().newCDPSession(page);
    const FPS = 15, COUNT = Math.round(190 / 3 * FPS);
    let t0 = null, n = 0, last = null, done;
    const finished = new Promise(r => done = r);
    cdp.on("Page.screencastFrame", f => {
      cdp.send("Page.screencastFrameAck", {sessionId: f.sessionId}).catch(() => {});
      if (t0 === null) t0 = f.metadata.timestamp;
      while (last && n < COUNT && t0 + n / FPS <= f.metadata.timestamp)
        fs.writeFileSync(path.join(dir, String(n++).padStart(4, "0") + ".jpg"), last, "base64");
      last = f.data;
      if (n >= COUNT) done();
    });
    await cdp.send("Page.startScreencast", {format: "jpeg", quality: 95, maxWidth: 2640, maxHeight: 1860});
    await finished;
    await cdp.send("Page.stopScreencast");
  } else console.error("usage: capture.cjs crew | panel | frames <dir>");
  await browser.close();
})();
