// The website in a browser. Reads site/dist, so build it first. CHROMIUM can name a browser that you have.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { spawn } from 'node:child_process'
import test, { after, before } from 'node:test'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const PORT = 4179
const base = `http://localhost:${PORT}/bloodstream/`
const axe = readFileSync(new URL('../node_modules/axe-core/axe.min.js', import.meta.url), 'utf8')
let browser, server
before(async () => {
  server = spawn(process.execPath, [fileURLToPath(new URL('../build.mjs', import.meta.url)), '--serve'], { env: { ...process.env, PORT }, stdio: ['ignore', 'pipe', 'inherit'] })
  await new Promise((resolve, reject) => {
    server.stdout.on('data', (b) => { if (String(b).includes('http://')) resolve() })
    server.on('exit', () => reject(new Error('the site does not build')))
  })
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM || undefined })
})
after(async () => { await browser?.close(); server?.kill() })

async function visit(t, path, viewport = { width: 1280, height: 900 }) {
  const context = await browser.newContext({ viewport, bypassCSP: false })
  const page = await context.newPage()
  const wrong = []
  page.on('pageerror', (e) => wrong.push(e.message))
  page.on('console', (m) => { if (m.type() === 'error') wrong.push(m.text()) })
  page.on('request', (r) => { if (!r.url().startsWith(base) && !r.url().startsWith('data:')) wrong.push(`request to ${r.url()}`) })
  t.after(async () => { await context.close() })
  await page.goto(base + path)
  return { page, wrong }
}
const answered = (page) => page.waitForSelector('.post.answer', { timeout: 20_000 })
const post = async (page, text) => { await page.fill('.composer textarea', text); await page.click('.composer button.main') }

test('the team answers, one agent is replaced, and its late commit is refused', async (t) => {
  const { page, wrong } = await visit(t, 'board.html')
  await answered(page)
  await page.click('.threads .head button')
  await post(page, '@lead Are retries safe?')
  // Freeze the reader that gets a task first.
  const reader = await page.waitForFunction(() => [...document.querySelectorAll('.roster li.working')].find((li) => li.textContent.includes('searches')))
  const button = await reader.asElement().$('button')
  await button.click()
  await page.waitForFunction(() => document.querySelector('.title').textContent.includes('retries'))
  await answered(page)
  await button.click()
  await page.waitForSelector('.roster .state:text("was refused")')
  assert.equal(await page.locator('.post.quote').count(), 3)
  assert.equal(await page.locator('.post.answer').count(), 1)
  assert.deepEqual(wrong, [])
})

test('the board survives a power cut and a reload', async (t) => {
  const { page, wrong } = await visit(t, 'board.html')
  await page.waitForSelector('.post')
  await page.click('.power button:has-text("Pull the plug")')
  await post(page, 'written while the power fails')
  await page.waitForSelector('.result:text("Nothing confirmed was lost")', { timeout: 15_000 })
  await page.waitForFunction(() => [...document.querySelectorAll('.post .text')].filter((p) => p.textContent === 'written while the power fails').length === 1)
  await answered(page)
  await page.locator('.post .fork').first().click()
  await post(page, 'another way')
  await page.waitForFunction(() => document.querySelector('.title').textContent === 'another way' && document.querySelectorAll('.post.shared').length === 1)
  await page.waitForTimeout(700)
  await page.reload()
  await page.waitForFunction(() => document.querySelectorAll('.list li').length === 2 && document.querySelectorAll('.post.shared').length === 1)
  assert.deepEqual(wrong, [])
})

for (const [name, viewport] of [['a phone', { width: 390, height: 844 }], ['a desktop', { width: 1440, height: 900 }]]) {
  for (const path of ['', 'board.html', 'docs/', 'docs/protocol.html']) {
    test(`/${path} on ${name} fits, and has no accessibility problem that axe finds`, async (t) => {
      const { page, wrong } = await visit(t, path, viewport)
      if (path === '') await page.waitForSelector('#tape .message')
      if (path === 'board.html') await page.waitForSelector('.post')
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      // The policy of the page forbids injected scripts, so axe comes in through the debugger.
      await page.evaluate(axe)
      const { violations } = await page.evaluate(() => globalThis.axe.run({ resultTypes: ['violations'] }))
      assert.deepEqual(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).slice(0, 4).join(', ')}`), [])
      assert.deepEqual(wrong, [])
    })
  }
}
