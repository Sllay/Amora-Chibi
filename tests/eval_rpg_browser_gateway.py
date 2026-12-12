"""Chromium -> actual loopback Core gateway -> isolated RPG child; no external calls.

Run from repo root with PYTHONPATH=core, playwright-core and
AMORA_RPG_TEST_CHROMIUM pointing at an installed Chromium.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import socket
import subprocess

from amora.operator_auth import issue_operator_token
from amora.time import SystemClock

from eval_altare_rpg_gateway import DEV, PILOT_PORT, launch, ready, stop


BROWSER = r"""
const assert = require('node:assert/strict');
const { readFile } = require('node:fs/promises');
const { chromium } = require('playwright-core');

async function main() {
  const base = process.env.RPG_FIXTURE_BASE;
  const browser = await chromium.launch({executablePath: process.env.AMORA_RPG_TEST_CHROMIUM || undefined,
                                         args:['--no-sandbox']});
  try {
    const page = await browser.newPage({viewport:{width:390,height:844}, acceptDownloads:true,
                                        reducedMotion:'reduce'});
    const errors = [];
    page.setDefaultTimeout(8000);
    page.on('pageerror', e => errors.push(e.message));
    page.on('response', async res => {
      if (res.status() >= 400) console.error('fixture HTTP:', res.status(), new URL(res.url()).pathname);
    });
    page.on('requestfailed', req => console.error('fixture network:', new URL(req.url()).pathname, req.failure()?.errorText));
    // Synthetic proxy origin for the real cloud security middleware on loopback.
    await page.route(base + '/**', async route => {
      const upstream = await route.fetch({
        headers: {...route.request().headers(), origin:'https://amora-pilot.example'},
        maxRedirects: 0,
      });
      await route.fulfill({response:upstream});
    });
    await page.addInitScript(credential => localStorage.setItem('amora.web.operator.v1', credential),
                            process.env.RPG_FIXTURE_OPERATOR);
    await page.goto(base + '/web/rpg-table');
    const title = page.getByLabel('Nome da nova campanha');
    try { await title.waitFor({timeout:3000}); }
    catch(error) { console.error('fixture gate:', await page.locator('#gate').innerText(), errors); throw error; }
    await title.fill('Fim de tarde na cidade');
    await page.locator('#world-preset').check();
    await page.getByRole('button', {name:'Criar campanha'}).click();
    await page.getByRole('heading', {name:'Lucas', exact:true}).waitFor();
    await page.getByRole('heading', {name:'Júlia', exact:true}).waitFor();
    const speakerText = page.getByLabel('Escreva seu turno');
    const home = 'O chá está pronto na cozinha.';
    const forest = 'O piquenique começa junto da trilha.';
    await speakerText.fill(home);
    await page.getByRole('button', {name:'Enviar turno'}).click();
    await page.locator('#transcript').getByText(home, {exact:true}).waitFor();
    const before = await page.locator('#active-scene').inputValue();
    assert.ok(before);
    await page.locator('#scene-editor summary').click();
    await page.locator('#scene-name').fill('Na trilha');
    await page.locator('#scene-place').selectOption({label:'Floresta'});
    await page.locator('#scene-form button[type=submit], #scene-form button:not([type])').click();
    await page.waitForFunction(prev => document.getElementById('active-scene').value !== prev, before);
    await page.locator('#scene-backdrop').waitFor();
    assert.match(await page.locator('#scene-backdrop').getAttribute('src'), /\/web\/rpg-media\/forest/);
    await speakerText.fill(forest);
    await page.getByRole('button', {name:'Enviar turno'}).click();
    await page.locator('#transcript').getByText(forest, {exact:true}).waitFor();
    assert.equal(await page.locator('#transcript').getByText(home, {exact:true}).count(), 0);
    const downloaded = page.waitForEvent('download');
    await page.getByRole('button', {name:'Baixar histórico (JSON)'}).click();
    const file = await downloaded;
    assert.match(file.suggestedFilename(), /\.json$/);
    const data = JSON.parse(await readFile(await file.path(), 'utf8'));
    assert.equal(data.campaign.name, 'Fim de tarde na cidade');
    assert.deepEqual(data.transcript.map(entry=>entry.text), [home,forest]);
    assert.equal(new Set(data.transcript.map(entry=>entry.scene_id)).size, 2);
    assert.ok(data.scenes.some(scene=>scene.name === 'Na trilha'));
    assert.equal(data.transcript.some(entry=>'_scene_witnesses' in entry), false);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
    console.log('RPG_BROWSER_GATEWAY_OK campaign, cast, scene, forest asset, chronological two-scene download, mobile viewport');
  } finally { await browser.close(); }
}
main().catch(err=>{console.error(err);process.exitCode=1});
"""


def main():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with TemporaryDirectory(prefix="rpg-browser-") as directory:
        child = launch(Path(directory, "isolated"), PILOT_PORT, gateway=False,
                       persistence_endpoint=os.getenv("AMORA_RPG_TEST_PG_ENDPOINT"))
        gateway = None
        try:
            ready(child, f"http://127.0.0.1:{PILOT_PORT}")
            gateway = launch(Path(directory, "gateway"), port, gateway=True)
            ready(gateway, base)
            env = dict(os.environ, RPG_FIXTURE_BASE=base,
                       RPG_FIXTURE_OPERATOR=issue_operator_token(DEV, SystemClock()))
            subprocess.run(["node", "-"], input=BROWSER, text=True, check=True, env=env, timeout=55)
        finally:
            if gateway:
                stop(gateway)
            stop(child)


if __name__ == "__main__":
    main()
