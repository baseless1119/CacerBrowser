// This file is only embedded in the temporary, hidden native test application.
(async () => {
  const invoke = window.__TAURI_INTERNALS__.invoke;
  const steps = [];
  const result = { ok: false, steps };
  function check(condition, name) {
    if (!condition) throw Error(name);
    steps.push(name);
  }
  async function until(selector, ready) {
    const deadline = Date.now() + 15000;
    do {
      const elements = [...document.querySelectorAll(selector)];
      if (elements.length && (!ready || ready(elements))) return elements;
      await new Promise(resolve => setTimeout(resolve, 80));
    } while (Date.now() < deadline);
    throw Error('Timeout: ' + selector);
  }
  try {
    const nav = await until(".nav button");
    nav.find(el => el.getAttribute("aria-label") === "下载记录").click();
    const files = await until(".dl-file", group => group.length === 200);
    files[1].click();
    await until(".dl-detail-actions .danger-text");
    const panel = document.querySelector(".downloads-panel");
    result.layout = { window: innerWidth, width: panel.clientWidth, content: panel.scrollWidth };
    check(innerWidth === 980 && panel.clientWidth === panel.scrollWidth &&
          document.documentElement.clientWidth === document.documentElement.scrollWidth, "200 downloads");
    document.querySelector(".dl-detail-actions .danger-text").click();
    const buttons = await until(".dialog-footer button");
    buttons.find(el => el.textContent.includes("移除记录")).click();
    await until(".dl-file", group => group.length === 199);
    const downloads = await invoke("list_downloads");
    check(downloads.length === 199 && downloads.every(item => item.id !== "item-1" && item.exists), "remove one");
    await invoke("save_download_settings", {settings:{proxy:"http://127.0.0.1:18080"}});
    const network = await invoke("download_settings");
    check(network.proxy.endsWith(":18080") && network.mirror === "https://example.invalid/saved", "preserve mirror");
    await invoke("save_download_settings", {settings:{proxy:""}});
    const env = await invoke("environment_check", {force:false});
    check(env.ready, "environment check");
    const [row] = await invoke("list_identities");
    check(row.id === "environment1" && row.name === "界面核对样本" && !row.running, "read local row");
    const id = row.id;
    const req = {name:"往返校验", note:"新备注", disabled_extensions:["example"]};
    await invoke("edit_identity", {id, req});
    const [edited] = await invoke("list_identities");
    check(edited.name === req.name && edited.disabled_extensions[0] === "example", "edit with selection");
    await invoke("edit_identity", {id, req:{...req, disabled_extensions:[]}});
    check((await invoke("list_identities"))[0].disabled_extensions.length === 0, "clear selection");
    const {file} = await invoke("export_pack", {id, name:"测试备份"});
    const single = await invoke("preview_pack", {file});
    check(single.id === id && single.conflict && single.files === 2, "single preview");
    const archive = env.root + "\\all.zip";
    const exported = await invoke("export_all_data", {archive});
    check(exported.profiles === 1 && exported.files === 2, "full export");
    const plan = await invoke("preview_restore", {archive});
    check(plan.conflicts.includes(id) && plan.replace === 2, "full preview");
    await invoke("delete_identity", {id, purge:false});
    const [entry] = await invoke("recovery_list");
    check(entry.kind === "trash" && entry.id === id && entry.valid, "recycle");
    let obsolete = false;
    try { await invoke("import_all_data", {archive, token:plan.token}); } catch (_) { obsolete = true; }
    check(obsolete && !(await invoke("list_identities")).length, "reject changed target");
    await invoke("recovery_restore", {kind:entry.kind, key:entry.key, asCopy:false});
    check((await invoke("list_identities"))[0].name === req.name, "restore original");
    const current = await invoke("preview_restore", {archive});
    check((await invoke("import_all_data", {archive, token:current.token})).files === 2, "full restore");
    const imported = await invoke("import_pack", {file, token:single.token});
    check(imported.id !== id && (await invoke("list_identities")).length === 2, "single copy");

    nav.find(el => el.getAttribute("aria-label") === "浏览器环境").click();
    (await until(".create-env"))[0].click();
    const [input] = await until(".grid input");
    const draft = "关闭前保留的草稿";
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, draft);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    const button = async label => (await until("button", all => all.some(el => el.textContent === label)))
      .find(el => el.textContent === label);
    (await button("保留草稿")).click();
    await button("继续填写");
    await invoke("qa_close");
    (await button("返回工作台")).click();
    (await button("继续填写")).click();
    check((await until(".grid input"))[0].value === draft, "cancel native close preserves draft");
    result.ok = true;
  } catch (error) {
    result.error = String(error);
  } finally {
    await invoke("qa_report", {result});
  }
})();
