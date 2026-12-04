// Explicit live check against the supplier and deployed cloud function.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const site = 'https://apisareva22-droid.github.io/alfaprom-kp-editor-summary/';
const suppliers = {
  hmru: {
    url: 'https://hmru.ru/catalog/markirovochnoe_i_etiketirovochnoe_oborudovanie/etiketirovshchiki/avtomaticheskiy_etiketirovshchik_dlya_paketov_hlmt_280p_vakuumnyy_zakhvat_termotransfernaya_pechat/',
    name: /HLMT-280P/i, description: /HLMT-280P/i, spec: /HUALIAN/i
  },
  hurakan: {
    url: 'https://hurakan.store/products/vakuumnyy-upakovshchik-hurakan-hkn-vac260e/',
    name: /HKN-VAC260E/i, description: /HKN-VAC260E/i, spec: /Мощность/i
  },
  vassilii: {
    url: 'https://vassilii.ru/catalog/v00_zapayshchiki_lotkov_/2089/',
    name: /Запайщик лотков VASSILII/i, description: /для ручной запайки контейнеров/i,
    spec: /273 х 200 мм/
  }
};
const supplier = suppliers[process.env.SUPPLIER || 'hmru'];

(async () => {
  const browser = await chromium.launch({channel:'chrome',headless:true});
  try {
    const page = await browser.newPage();
    page.on('pageerror', error => console.error(error.message));
    page.on('requestfailed', request => console.error(new URL(request.url()).hostname, request.failure()?.errorText));
    if (!process.env.TEST_URL) {
      // Reproduce an interrupted gallery request and verify automatic recovery.
      await page.route(url => url.hostname === 'functions.yandexcloud.net' && url.searchParams.get('type') === 'image',
        route => route.abort('connectionaborted'), {times:1});
      await page.route(site, route => route.fulfill({
        path:path.join(__dirname,'..','index.html'), contentType:'text/html; charset=utf-8'
      }));
    }
    await page.goto(process.env.TEST_URL || site);
    const card = page.locator('.product-editor-card').first();
    const field = card.locator('.rich-editor');
    const isVassilii = supplier === suppliers.vassilii;
    if (isVassilii) {
      // Old imports stored the equipment title as a formatted, nonempty description.
      await card.locator('[data-field="productName"]').fill('Запайщик лотков VASSILII');
      await field.fill('Запайщик лотков VASSILII');
      await page.reload();
    }
    async function importEquipment() {
      await card.getByRole('button',{name:'Добавить оборудование по ссылке'}).click();
      await card.getByRole('textbox',{name:'Ссылка на оборудование'}).fill(supplier.url);
      const metadata = page.waitForResponse(response => {
        const url = new URL(response.url());
        return response.ok() && url.searchParams.get('type') === 'product' && url.searchParams.get('url') === supplier.url;
      });
      await card.getByRole('button',{name:'Добавить',exact:true}).click();
      return (await metadata).json();
    }
    const imported = await importEquipment();
    const picker = page.getByRole('dialog',{name:'Фотографии для КП'});
    const tiles = picker.getByRole('group');
    const hmru = supplier === suppliers.hmru;
    await picker.waitFor();
    assert.equal(await picker.locator('[aria-pressed=true]').count(),0);
    if (!isVassilii) {
      await tiles.nth(0).getByRole('button',{name:'В начало КП'}).click();
      if (hmru) {
        await tiles.nth(1).getByRole('button',{name:'В начало КП'}).click();
        await tiles.nth(2).getByRole('button',{name:'В начало КП'}).click();
        await tiles.nth(2).getByRole('button',{name:'В описание'}).click();
        assert.equal(await tiles.nth(2).getByRole('button',{name:'В начало КП'}).getAttribute('aria-pressed'),'false');
      }
    }
    await picker.getByRole('button',{name:isVassilii ? 'Добавить без фото' : /Добавить выбранные/}).click();
    const status = card.getByRole('status').filter({hasText:'Импорт завершён'});
    await status.waitFor({timeout:180000});
    assert.doesNotMatch(await status.textContent(), /Пропущено/);
    assert.match(await card.locator('[data-field="productName"]').inputValue(), supplier.name);
    const price = await card.locator('[data-field="price"]').inputValue();
    assert.ok(Number(price)>0);
    const specs = await card.locator('[data-field="specsText"]').inputValue();
    assert.match(specs,supplier.spec);
    assert.match(await card.locator('.rich-editor').textContent(),supplier.description);
    const photos = await page.evaluate(()=>state.products[0].photoIds.length);
    assert.equal(photos,isVassilii ? 0 : hmru ? 2 : 1);
    await page.waitForFunction(n=>document.querySelectorAll('#previewPages .product-photo-frame img').length === n,photos+(hmru?1:0));
    await page.locator('#previewPages').filter({hasText:supplier.description}).filter({hasText:supplier.spec}).waitFor();
    const preview = await page.locator('#previewPages').innerText();
    assert.match(preview,supplier.description);
    assert.match(preview,supplier.spec);
    if (hmru) {
      assert.ok(imported.images.length > 2);
      assert.equal(await card.locator('.rich-editor [data-inline-photo-grid] .photo-editor-item').count(),1);
      assert.equal(await page.locator('#previewPages .kp-inline-photo img').count(),1);
      await page.reload();
      assert.equal(await page.evaluate(()=>state.products[0].photoIds.length),2);
      await page.waitForFunction(()=>document.querySelectorAll('#previewPages .kp-inline-photo img').length === 1);
    }
    if (isVassilii) {
      const norm = text => text.replace(/\s+/g, ' ').trim();
      const full = norm(imported.description);
      assert.match(full, /^Аппарат для ручной запайки контейнеров Vassilii/);
      assert.match(full, /через короткое время исчезнет\.$/);
      assert.equal(norm(await field.innerText()),full);
      const previewDescription = page.locator('#previewPages .kp-description');
      assert.equal(norm((await previewDescription.allInnerTexts()).join(' ')),full);
      const photoIds = await page.evaluate(()=>state.products[0].photoIds);
      await importEquipment();
      await picker.waitFor();
      assert.equal(await tiles.count(),1);
      await picker.getByRole('button',{name:'Отмена'}).click();
      assert.deepEqual(await page.evaluate(()=>state.products[0].photoIds),photoIds);
      await card.getByRole('button',{name:'Добавить оборудование по ссылке'}).click();
      await field.fill('Комментарий менеджера.');
      const append = card.getByRole('button',{name:'Дополнить моё описание текстом поставщика'});
      await importEquipment();
      await picker.getByRole('button',{name:'Добавить без фото'}).click();
      await append.waitFor({timeout:180000});
      assert.equal(await field.innerText(),'Комментарий менеджера.');
      await append.click();
      await page.reload();
      assert.equal(norm(await field.innerText()),'Комментарий менеджера. '+full);
      assert.deepEqual(await page.evaluate(()=>state.products[0].photoIds),photoIds);
    }
    if (process.env.IMPORT_SCREENSHOT) await card.locator('.product-editor-head').screenshot({path:process.env.IMPORT_SCREENSHOT});
    console.log({price, photos, characteristics:specs.split('\n').length});
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1});

