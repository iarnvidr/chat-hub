const $ = id => document.getElementById(id);
const modes = {research:'Deep Research', council:'Model Council', learn:'Learn Step by Step'};
const guidance = {
  official: 'Prioritize primary sources, such as official publications and original reports. Cite them directly.',
  academic: 'Prioritize peer-reviewed studies and academic publications. Cite the original papers.',
  news: 'Prioritize recent reporting from reputable news outlets. Include publication dates and links.',
};

export function instruction(source, sites) {
  if (source !== 'sites') return guidance[source] || '';
  const domains = sites.trim().toLowerCase().split(/[\s,]+/);
  if (domains.length > 10 || domains.some(d => d.length > 253 ||
      !/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(d))) return null;
  return 'Use only sources from ' + domains.join(', ') + '. If these sites lack evidence, say so.';
}

export function fileProblem(files, accept) {
  if (files.length > 3 || files.reduce((total, f) => total + f.size, 0) > 8 * 1024 * 1024)
    return 'Choose up to 3 files totaling 8 MB or less.';
  if (new Set(files.map(f => f.name)).size !== files.length) return 'Choose files with distinct names.';
  if (files.some(f => !f.size || !/^[^/\\:\x00-\x1f\x7f]{1,160}$/.test(f.name) ||
      !accept.split(',').includes(f.name.toLowerCase().match(/\.[a-z0-9]+$/)?.[0])))
    return 'Choose a nonempty image, PDF, Office document, text or data file with a short filename.';
  return '';
}

function encodeFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = reader.onabort = reject;
    reader.onload = () => resolve({name:file.name, data:reader.result.split(',')[1]});
    reader.readAsDataURL(file);
  });
}

export function createOptions() {
  const mode = $('new-mode'), model = $('new-model'), source = $('new-source'),
    sites = $('new-sites'), info = $('new-info'), files = $('new-files'), uploads = $('new-uploads');
  let serial = 0, active = false, menu = null, loading = false, chosen = [], problem = '';
  const hint = () => instruction(source.value, sites.value);

  function render() {
    const tool = mode.value !== 'search';
    $('new-options').hidden = $('new-attach').hidden = !active;
    mode.disabled = !menu?.modes?.length;
    model.disabled = tool || !menu?.models?.length;
    $('new-attach').disabled = !menu?.files;
    $('new-retry').hidden = loading || !!menu;
    info.textContent = loading ? 'Checking your Perplexity options…' : !menu
      ? 'Couldn’t load your account options. Search is still available.'
      : tool ? 'Perplexity chooses the model for this mode.' : '';
    sites.hidden = source.value !== 'sites';
    $('new-guidance').hidden = !source.value;
    $('new-guidance').textContent = hint() === null
      ? 'Enter up to 10 domain names separated by commas.'
      : 'Added to your prompt as guidance only — “' + hint() + '”';
    uploads.hidden = !active || (!chosen.length && !problem);
    uploads.replaceChildren();
    for (const file of chosen) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = '×  ' + file.name;
      button.setAttribute('aria-label', 'Remove ' + file.name);
      button.onclick = () => { chosen = chosen.filter(f => f !== file); problem = ''; render(); };
      uploads.append(button);
    }
    if (problem) {
      const clear = document.createElement('button');
      clear.type = 'button';
      clear.textContent = 'Dismiss';
      clear.onclick = () => { problem = ''; render(); };
      uploads.append(problem, clear);
    } else if (chosen.length) uploads.append('Files go to Perplexity when you send. ChatHub saves the conversation.');
  }

  function listModels() {
    const tool = mode.value !== 'search';
    model.replaceChildren(new Option(tool ? 'Automatic' : 'Account default', ''));
    if (!tool && menu?.models.length) {
      if (menu.selected) model.replaceChildren();
      for (const name of menu.models) model.add(new Option(name, name));
      model.value = menu.selected || '';
    }
  }

  async function load() {
    if (loading) return;
    const id = ++serial;
    loading = true;
    render();
    let result;
    try { result = await window.ChatHub.session.perplexityOptions(); } catch {}
    if (id !== serial) return;
    loading = false;
    menu = result?.state === 'ready' ? result : null;
    mode.replaceChildren(new Option('Search', 'search'));
    for (const key of menu?.modes || []) if (modes[key]) mode.add(new Option(modes[key], key));
    listModels();
    render();
  }

  mode.onchange = () => { listModels(); render(); };
  model.onchange = () => { if (menu) menu.selected = model.value; };
  source.onchange = sites.oninput = render;
  $('new-retry').onclick = load;
  $('new-attach').onclick = () => files.click();
  $('new-attach').title = 'Up to 3 files, 8 MB total';
  files.onchange = () => {
    const next = [...chosen, ...files.files];
    files.value = '';
    problem = fileProblem(next, files.accept);
    if (!problem) chosen = next;
    render();
  };

  return {
    show(visible) {
      if (visible === active) return;
      active = visible;
      if (visible && !menu) load();
      render();
    },
    reset() {
      serial++;
      active = loading = false;
      menu = null;
      chosen = [];
      source.value = sites.value = files.value = problem = '';
      mode.replaceChildren(new Option('Search', 'search'));
      listModels();
      render();
    },
    reload() { if (active) load(); },
    prepare(text) {
      const extra = hint();
      if (extra === null) return {error:'Enter valid domain names, such as example.org.'};
      if (problem) return {error:problem};
      if (chosen.length && !menu?.files) return {error:'Reload file support or remove the files before sending.'};
      const settings = {mode:mode.value, model:model.value};
      const pending = chosen.slice();
      return {
        text:extra ? text.trimEnd() + '\n\n' + extra : text,
        encode:async () => ({...settings, files:await Promise.all(pending.map(encodeFile))}),
      };
    },
  };
}
