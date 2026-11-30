'use strict';
(() => {
  // Capture the owner bootstrap once, then remove it before any async work or routing.
  const bootstrapFragment = new URLSearchParams(location.hash.slice(1));
  let startupAccess = bootstrapFragment.get('access');
  if (bootstrapFragment.has('access')) {
    history.replaceState(null, '', `${location.pathname}${location.search}#overview`);
    bootstrapFragment.delete('access');
  }
  const $ = (selector) => document.querySelector(selector);
  const content = $('#content');
  const dialog = $('#connection-dialog');
  const form = $('#connection-form');
  const paths = {
    overview: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    connections: '<path d="m9 15 6-6M8 17l-1 1a4.24 4.24 0 0 1-6-6l4-4a4.24 4.24 0 0 1 6 0m2-1 1-1a4.24 4.24 0 0 1 6 6l-4 4a4.24 4.24 0 0 1-6 0" transform="translate(1 0)"/>',
    models: '<path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/>',
    activity: '<path d="M4 5h16M4 12h16M4 19h10"/>',
    diagnostics: '<path d="M4 4v16h16M7 13l4-5 4 8 5-10"/>',
    shield: '<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z"/><path d="m8.5 11.5 2.5 2.5 4.5-5"/>',
    star: '<path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9L12 3Z"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    terminal: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
    circle: '<circle cx="12" cy="12" r="8"/><path d="M12 8v5m0 3h.01"/>',
    arrow: '<path d="M5 12h14m-5-5 5 5-5 5"/>',
    refresh: '<path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.6 8a7 7 0 0 1 11.6-3L20 8M4 16l2.8 3A7 7 0 0 0 18.4 16"/>',
    trash: '<path d="M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7"/>',
    edit: '<path d="m14 5 5 5M4 20l5-1L21 7a2 2 0 0 0-5-5L4 14v6Z"/>',
  };
  const icon = (name) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name] || paths.circle}</svg>`;
  document.querySelectorAll('[data-icon]').forEach((element) => { element.innerHTML = icon(element.dataset.icon); });
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[character]));
  let state = null;
  let preview = null;
  let activityData = null;
  let antigravityCatalog = null;
  let opencodexCatalog = null;
  let confirmationTimer;
  let confirmationFingerprint = '';
  const confirmationsPanel = $('#hook-confirmations');
  let running = false;
  let focusReturn = null;
  let toastTimer;
  let csrfToken = '';
  let sessionToken = '';
  let sessionStorageAvailable = true;
  const sessionStorageKey = 'crew-unified-session';
  // This is only the local dashboard credential. Provider keys never enter storage.
  try { sessionToken = sessionStorage.getItem(sessionStorageKey) || ''; }
  catch { sessionStorageAvailable = false; }
  function rememberSession() {
    try { sessionStorage.setItem(sessionStorageKey, sessionToken); }
    catch { sessionStorageAvailable = false; }
  }
  function forgetSession() {
    sessionToken = '';
    try { sessionStorage.removeItem(sessionStorageKey); }
    catch { sessionStorageAvailable = false; }
  }
  const provider = (route) => route === 'opencodex' ? {name:'OpenCodex',letter:'O',family:'opencodex'} : route?.startsWith('codex') || route?.startsWith('openai') ? {name:'OpenAI',letter:'O',family:'codex'} : route?.startsWith('claude') || route?.startsWith('anthropic') ? {name:'Anthropic',letter:'A',family:'claude'} : {name:'Google',letter:'G',family:'gemini'};
  const fullModel = (connection) => `${connection.route}/${connection.model}`;
  const connections = () => Array.isArray(state?.connections) ? state.connections : [];
  const selected = () => connections().find((connection) => connection.selected || fullModel(connection) === state?.selected_model);
  const routeCheck = (route) => state?.diagnostics?.providers?.find((item) => item.route === route);
  const badge = (label, type='') => `<span class="badge ${type}">${type === 'mint' ? '<span class="dot"></span>' : ''}${esc(label)}</span>`;
  const logo = (route) => `<span class="provider-logo" aria-hidden="true">${provider(route).letter}</span>`;
  const page = () => ['overview','connections','models','diagnostics','activity'].includes(location.hash.slice(1)) ? location.hash.slice(1) : 'overview';
  function notify(message, error=false) {
    const announcement = $('#announcement');
    clearTimeout(toastTimer);
    announcement.textContent = message;
    announcement.className = `toast${error ? ' error' : ''}`;
    announcement.hidden = false;
    toastTimer = setTimeout(() => { announcement.hidden = true; }, 6500);
  }
  async function api(path, body) {
    const options = {headers:{'Accept':'application/json'}, cache:'no-store', credentials:'omit', redirect:'error'};
    if (sessionToken) options.headers.Authorization = `Bearer ${sessionToken}`;
    if (body !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      if (path !== '/api/session') options.headers['X-CSRF-Token'] = csrfToken;
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    let data;
    try { data = await response.json(); } catch { throw new Error('The local server returned an unreadable response. Refresh and try again.'); }
    if (!response.ok) {
      const failure = new Error(data.error || 'The local action could not be completed.');
      failure.status = response.status;
      if (response.status === 401 && path !== '/api/session') ownerGate('This dashboard session has expired. Reopen the private startup page from your terminal.');
      throw failure;
    }
    return data;
  }
  const timestamp = (value) => { const date = new Date(value); return Number.isNaN(date.getTime()) ? 'Unknown' : date.toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'}); };
  function heading(title, description, action='') {
    return `<div class="page-heading"><div><p class="eyebrow">MODEL WORKSPACE</p><h1>${title}</h1><p>${description}</p></div>${action}</div>`;
  }
  function ownerGate(message='Open the dashboard from the terminal that started it.') {
    if (dialog.open) dialog.close();
    state = null;
    clearTimeout(confirmationTimer);
    confirmationFingerprint = '';
    if (confirmationsPanel) { confirmationsPanel.hidden = true; confirmationsPanel.replaceChildren(); }
    preview = null;
    csrfToken = '';
    forgetSession();
    const meta = $('meta[name="crew-unified-csrf"]');
    if (meta) meta.content = '';
    content.setAttribute('aria-busy','false');
    $('#connection-count').textContent = '—';
    content.innerHTML = heading('Open your local workspace', 'This page needs the private startup link from your terminal.') +
      `<section class="panel owner-gate"><span class="empty-icon">${icon('shield')}</span><h2>Open from your terminal</h2><p>${esc(message)}</p><pre><code>crew-unified dashboard</code></pre><p>The command opens an owner-only startup page on this machine. Open that page to authorize this browser, then your connections will appear.</p><button class="button" data-action="reload">${icon('refresh')} Check this browser again</button></section>`;
  }
  const addButton = () => `<button class="button primary" data-action="add" aria-label="Add connection">${icon('plus')} Add connection</button>`;
  function empty(title='Your first connection starts here', description='Choose a direct connection or an existing OpenCodex proxy. Your Crew tools and Kiro settings stay in one place.') {
    return `<div class="panel empty-state"><span class="empty-icon">${icon('connections')}</span><h2>${title}</h2><p>${description}</p>${addButton()}</div>`;
  }
  function policyPath() {
    return `<div class="section-heading"><div><h2>Different models. The same rules.</h2><p>The model changes. Your shared execution path stays in place.</p></div></div><div class="policy-path"><div class="path-node"><span class="path-icon">${icon('models')}</span><div><strong>Model connection</strong><small>${esc(state?.selected_model || 'Choose a connection')}</small></div></div><span class="path-arrow" aria-hidden="true">→</span><div class="path-node"><span class="path-icon">${icon('shield')}</span><div><strong>Shared Kiro policy</strong><small>Permissions · context · agent settings</small></div></div><span class="path-arrow" aria-hidden="true">→</span><div class="path-node"><span class="path-icon">${icon('terminal')}</span><div><strong>Crew tools</strong><small>One runtime for every provider</small></div></div></div><p class="policy-note">${icon('circle')}Provider CLIs supply inference only. Crew integration requires the Unified host patch.</p>`;
  }
  function connectionTable(limit) {
    const items = limit ? connections().slice(0, limit) : connections();
    return `<div class="panel table-scroll"><table class="connection-table"><thead><tr><th scope="col">Connection</th><th scope="col" class="model-cell">Model</th><th scope="col" class="status-cell">Connection check</th><th scope="col"><span class="visually-hidden">Actions</span></th></tr></thead><tbody>${items.map((item) => {
      const check = routeCheck(item.route);
      return `<tr><td><div class="connection-name">${logo(item.route)}<div><strong>${esc(item.label || provider(item.route).name)} ${item.selected || fullModel(item) === state.selected_model ? '<span class="inline-selected">Selected</span>' : ''}</strong><small>${esc(item.route)} · ${item.route === 'opencodex' ? 'Local proxy' : item.route === 'antigravity-oauth' ? 'Google OAuth' : item.route.endsWith('-login') ? 'CLI login' : 'API key'}${item.route.endsWith('-api') && item.key_present ? ' saved' : ''}</small></div></div></td><td class="model-cell"><code>${esc(item.model)}</code></td><td class="status-cell">${item.latest_test ? badge(item.latest_test.status === 'success' ? 'Test passed' : 'Test failed', item.latest_test.status === 'success' ? 'mint' : 'amber') : check ? badge(check.ready ? 'Local checks passed' : 'Needs setup', check.ready ? 'mint' : 'amber') : badge('Not checked')}</td><td><div class="row-actions"><button class="button" data-action="test-connection" data-id="${esc(item.id)}" aria-label="Test ${esc(item.label || item.route)}">Test</button><button class="button" data-action="edit" data-id="${esc(item.id)}" aria-label="Edit ${esc(item.label || item.route)}">Edit</button>${page() === 'connections' ? `<button class="icon-button" data-action="delete" data-id="${esc(item.id)}" aria-label="Delete ${esc(item.label || item.route)}">${icon('trash')}</button>` : ''}</div></td></tr>`;
    }).join('')}</tbody></table></div>`;
  }
  function overview() {
    const active = selected();
    const check = active && routeCheck(active.route);
    const crewReady = Boolean(state.crew?.ready);
    const applied = active && state.crew?.applied_model === fullModel(active);
    const nextAction = connections().length && !active ? `<a class="button primary" href="#models">${icon('models')} Choose a model</a>` : addButton();
    const noModelContent = connections().length
      ? '<p>Select one of your saved connections to choose the model Crew will use.</p><a class="text-link" href="#models">Choose a model →</a>'
      : '<p>Add a connection, then choose the model you want Crew to use.</p>';
    return heading('Overview', 'Your models, connected to one Crew workspace.', nextAction) + setupProgress(active) +
      `<div class="overview-grid"><section class="panel panel-pad" aria-label="Selected model"><div class="panel-top"><span class="panel-label">SELECTED CONNECTION</span>${active ? badge('Selected locally','mint') : badge('Needs setup','amber')}</div>${active ? `<div class="selected-model">${logo(active.route)}<div><div class="model-name">${esc(active.label || active.model)}</div><code class="model-route">${esc(fullModel(active))}</code></div></div><div class="selected-footer"><span>${applied ? 'Saved in Crew settings' : 'Not applied to Crew yet'}</span><a class="text-link" href="#models">Manage model ${icon('arrow')}</a></div>` : `<div class="empty-state compact"><span class="empty-icon">${icon('models')}</span><h2>No model selected</h2>${noModelContent}</div>`}</section><section class="panel panel-pad" aria-label="Workspace checks"><div class="panel-top"><span class="panel-label">WORKSPACE CHECKS</span><a href="#diagnostics" class="text-link">Details ${icon('arrow')}</a></div><ul class="check-list"><li><span class="check-icon ${check?.ready ? 'ok' : ''}">${icon(check?.ready ? 'check' : 'circle')}</span>Local prerequisites<span class="check-detail">${check ? check.ready ? 'Passed' : 'Needs setup' : 'Not checked'}</span></li><li><span class="check-icon ${crewReady ? 'ok' : 'warn'}">${icon(crewReady ? 'check' : 'circle')}</span>Crew integration<span class="check-detail">${crewReady ? 'Patch detected' : 'Needs setup'}</span></li><li><span class="check-icon">${icon('circle')}</span>Live model test<span class="check-detail">${active?.latest_test ? active.latest_test.status === 'success' ? 'Passed' : 'Failed' : 'Not checked'}</span></li></ul></section></div>`+
      `<div class="section-heading"><div><h2>Connections <span class="section-count">${connections().length}</span></h2><p>Manage your CLI logins and API connections.</p></div><a class="text-link" href="#connections">View all ${icon('arrow')}</a></div>`+
      (connections().length ? connectionTable(4) : empty()) + policyPath();
  }
  function setupProgress(active) {
    const steps = [
      ['Save a connection', connections().length > 0],
      ['Test model access', active?.latest_test?.status === 'success'],
      ['Prepare Crew', Boolean(state.crew?.ready)],
      ['Apply your model', Boolean(active && state.crew?.applied_model === fullModel(active))],
    ];
    if (steps.every((item) => item[1])) return '';
    return `<section class="panel setup-progress" aria-label="First connection setup"><div><strong>Finish your first connection</strong><a class="text-link" href="https://github.com/mindsurf0176/crew-unified/blob/main/docs/install.md" target="_blank" rel="noopener noreferrer">Installation guide ↗</a></div><ol>${steps.map(([name,done],index) => `<li class="${done ? 'complete' : ''}"><span aria-hidden="true">${done ? '✓' : index+1}</span>${name}${done ? '<span class="visually-hidden"> completed</span>' : ''}</li>`).join('')}</ol></section>`;
  }
  function connectionResults() {
    const checked = connections().filter((item) => item.latest_test);
    if (!checked.length) return '<p class="policy-note">Test sends one model request using the selected account. It can consume subscription allowance or API credits.</p>';
    return `<section class="connection-results" aria-label="Latest model tests">${checked.map((item) => {
      const result = item.latest_test;
      return `<div class="notice ${result.status === 'success' ? '' : 'error'}">${icon(result.status === 'success' ? 'check' : 'circle')}<div><strong>${esc(item.label || fullModel(item))}: ${result.status === 'success' ? 'Test passed' : 'Needs attention'}</strong><p>${esc(result.message)}</p><small>${esc(result.checked_at)} · ${Number.isFinite(result.latency_ms) ? `${result.latency_ms} ms` : 'Latency unavailable'}</small></div></div>`;
    }).join('')}</section>`;
  }
  function activity() {
    const data = activityData;
    const summary = data?.summary;
    return heading('Activity','The last 200 model requests in this workspace. Prompts, responses and keys are excluded.',`<button class="button run-checks" data-action="activity-refresh">${icon('refresh')} Refresh</button>`)+
      (!data ? '<div class="panel loading-state" role="status"><span class="spinner"></span> Loading local request records…</div>' : !data.records?.length ? '<section class="panel empty-state"><span class="empty-icon">'+icon('activity')+'</span><h2>No requests recorded</h2><p>Test a connection or send a request through the Unified runtime. Local diagnostics do not create model usage.</p><a class="button" href="#connections">View connections</a></section>' :
      `<div class="activity-summary"><div class="panel panel-pad"><span class="panel-label">RETAINED REQUESTS</span><strong>${Number(summary?.requests || 0)}</strong></div><div class="panel panel-pad"><span class="panel-label">SUCCEEDED / FAILED</span><strong>${Number(summary?.successes || 0)} / ${Number(summary?.failures || 0)}</strong></div><div class="panel panel-pad"><span class="panel-label">REPORTED TOKENS</span><strong>${summary?.total_tokens == null ? 'Unavailable' : Number(summary.total_tokens).toLocaleString()}</strong><p>${Number(summary?.usage_known_requests || 0)} requests reported token usage. Costs are not estimated.</p></div></div><div class="panel table-scroll"><table class="connection-table activity-table"><thead><tr><th>Time</th><th>Model</th><th>Result</th><th>Latency</th><th>Tokens</th></tr></thead><tbody>${data.records.map((record) => `<tr><td><time>${esc(timestamp(record.checked_at || record.timestamp || ''))}</time></td><td><code>${esc(record.route)}/${esc(record.model)}</code></td><td>${badge(record.status === 'success' ? 'Passed' : 'Failed',record.status === 'success' ? 'mint' : 'amber')}<small>${esc(record.message || record.code || '')}</small></td><td>${Number.isFinite(record.latency_ms) ? record.latency_ms+' ms' : '—'}</td><td>${record.usage?.total_tokens == null ? 'Unavailable' : Number(record.usage.total_tokens).toLocaleString()}</td></tr>`).join('')}</tbody></table></div>`);
  }
  async function loadActivity() {
    try { activityData = await api('/api/activity'); render(); }
    catch (failure) { if (state) content.innerHTML = heading('Activity unavailable',failure.message)+`<button class="button" data-action="activity-refresh">Try again</button>`; }
  }
  function connectionPage() {
    return heading('Connections', 'Choose a direct connection or an existing OpenCodex proxy.', addButton())+
      `<div class="notice">${icon('shield')}<div>Saved profiles are local configuration.<p>Saving a connection does not validate authentication, spend API credits, or update Crew settings.</p></div></div>`+
      (connections().length ? connectionTable() + connectionResults() : empty());
  }
  function applyPanel() {
    const crew = state.crew || {};
    return `<section class="panel panel-pad apply-panel" aria-labelledby="crew-apply-heading"><div class="apply-intro"><div><p class="eyebrow">CREW SETTINGS</p><h2 id="crew-apply-heading">Review before applying</h2><p>${esc(crew.note || 'Preview the selected model changes, then explicitly apply them to your Crew configuration.')}</p></div><button class="button" data-action="preview" ${!state.selected_model ? 'disabled' : ''}>Preview changes ${icon('arrow')}</button></div>${!crew.ready ? `<div class="notice apply-notice">${icon('circle')}<div>Unified Crew setup required.<p>A saved model profile does not install the host integration. Follow the setup guide before applying.</p><a class="text-link" href="https://github.com/mindsurf0176/crew-unified#readme" target="_blank" rel="noopener noreferrer">Open setup guide ↗</a></div></div>` : ''}${preview ? `<div class="preview-result"><h3>Proposed changes</h3><pre>${esc(Array.isArray(preview.changes) ? preview.changes.map((change) => `${change.field}\n  Before: ${typeof change.before === 'string' ? change.before : JSON.stringify(change.before)}\n  After:  ${typeof change.after === 'string' ? change.after : JSON.stringify(change.after)}`).join('\n\n') || 'No settings changes.' : JSON.stringify(preview.changes, null, 2))}</pre>${(preview.notes || []).map((note) => `<p class="policy-note">${esc(note)}</p>`).join('')}<div class="apply-actions"><p>${preview.ready ? 'Only the previewed changes will be applied.' : 'Resolve the setup requirements before applying.'}</p><button class="button primary" data-action="apply" ${preview.ready ? '' : 'disabled'}>Apply to Crew</button></div></div>` : ''}</section>`;
  }
  function models() {
    return heading('Models', 'Choose a saved connection, then review the change in Crew.')+
      (connections().length ? `<div class="model-list">${connections().map((item) => {
        const active = item.selected || fullModel(item) === state.selected_model;
        return `<div class="panel model-row"><div class="connection-name">${logo(item.route)}<div><strong>${esc(item.label || item.model)}</strong><small><code>${esc(fullModel(item))}</code></small></div></div>${active ? badge('Selected locally','mint') : `<button class="button" data-action="select" data-id="${esc(item.id)}">Select model</button>`}</div>`;
      }).join('')}</div>` : empty('Choose a model after adding a connection'))+applyPanel()+policyPath();
  }
  function diagnostics() {
    const report = state.diagnostics;
    return heading('Diagnostics','Read-only local checks. No sign-in or paid inference runs.',`<button class="button primary run-checks" data-action="diagnose">${icon('refresh')} Run checks</button>`)+
      `<div class="notice">${icon('circle')}<div>Live auth not checked.<p>A CLI version or a saved key does not prove account access. These checks do not contact a model provider.</p></div></div>`+
      opencodexPanel(state?.opencodex) + '<details class="optional-diagnostics"><summary>Experimental direct Google OAuth diagnostics</summary>' + antigravityPanel(state?.google_oauth) + '</details>' + (report ? `<section class="panel diagnostic-list" aria-label="Local diagnostic results">${(report.providers || []).map((item) => `<div class="diagnostic-item"><span class="check-icon ${item.ready ? 'ok' : 'warn'}">${icon(item.ready ? 'check' : 'circle')}</span><div><strong>${esc(item.route)}</strong><p>${esc(item.note || 'No details returned.')}</p></div>${badge(item.ready ? 'Local checks passed' : 'Needs setup',item.ready ? 'mint' : 'amber')}</div>`).join('') || '<div class="empty-state compact"><h2>No provider results</h2><p>The local server returned no provider checks.</p></div>'}</section><details class="diagnostic-details"><summary>View full local report</summary><pre class="diagnostic-json">${esc(JSON.stringify(report,null,2))}</pre></details>` : `<div class="panel empty-state"><span class="empty-icon">${icon('diagnostics')}</span><h2>No checks run yet</h2><p>Check installed CLI compatibility, local key presence, and Crew registration. Your credentials are never displayed.</p><button class="button" data-action="diagnose">${icon('refresh')} Run local checks</button></div>`);
  }
  function opencodexPanel(check) {
    return `<section class="panel panel-pad antigravity-panel"><div class="panel-top"><span class="panel-label">OPENCODEX CONNECTION</span>${badge(check?.configured ? 'Configured locally' : 'Needs setup', check?.configured ? 'mint' : 'amber')}</div><h2>Connect models in OpenCodex</h2><p>Provider sign-in and model connections are managed by OpenCodex. Crew keeps tool execution, approvals, hooks and agent settings.</p><button class="button" data-action="opencodex-open">Open OpenCodex</button><button class="button" data-action="opencodex-models">Fetch model catalog</button><a class="text-link" href="https://github.com/mindsurf0176/crew-unified/blob/main/docs/opencodex.md" target="_blank" rel="noopener noreferrer">Setup guide ↗</a>${opencodexCatalog ? `<div class="catalog-result"><p>${esc(opencodexCatalog.note || 'Catalog access does not verify model inference.')}</p>${opencodexCatalog.models?.length ? `<ul>${opencodexCatalog.models.map((model) => `<li><code>${esc(model)}</code></li>`).join('')}</ul>` : '<p>No usable catalog was returned. Check the local proxy and connection setup.</p>'}</div>` : ''}</section>`;
  }
  function antigravityPanel(check) {
    return `<section class="panel panel-pad antigravity-panel"><div class="panel-top"><span class="panel-label">DIRECT GOOGLE OAUTH</span>${badge(check?.authenticated ? 'Signed in locally' : 'Sign-in required', check?.authenticated ? 'mint' : 'amber')}</div><h2>Keep a separate Crew Google login</h2><p>Direct OAuth and HTTP, using the public compatibility registration. Google controls service access; consumer subscription support and model access remain unverified.</p>${check?.account_email ? `<p>Signed-in account: <code>${esc(check.account_email)}</code></p>` : ''}<button class="button" data-action="antigravity-login">Open Google sign-in</button><button class="button" data-action="antigravity-models">Fetch direct model catalog</button><a class="text-link" href="https://github.com/mindsurf0176/crew-unified/blob/main/docs/antigravity.md" target="_blank" rel="noopener noreferrer">Connection details ↗</a>${antigravityCatalog ? `<div class="catalog-result"><p>${esc(antigravityCatalog.note)}</p>${antigravityCatalog.models?.length ? `<ul>${antigravityCatalog.models.map((model) => `<li><code>${esc(model)}</code></li>`).join('')}</ul>` : '<p>No usable model catalog was returned. Check the sign-in and service access result above.</p>'}</div>` : ''}</section>`;
  }
  async function pollConfirmations() {
    clearTimeout(confirmationTimer);
    if (!state || !confirmationsPanel) return;
    try {
      const data = await api('/api/confirmations');
      if (!state) return;
      const fingerprint = JSON.stringify(data.pending || []);
      if (fingerprint === confirmationFingerprint) return;
      confirmationFingerprint = fingerprint;
      confirmationsPanel.hidden = !data.pending?.length;
      confirmationsPanel.innerHTML = (data.pending || []).map((item) => `<div class="panel panel-pad hook-confirmation"><p class="eyebrow">EXPLICIT CONFIRMATION REQUIRED</p><h2>${esc(item.entry?.name || item.event)} hook</h2><p>This configured hook is waiting. Existing tool auto-approval does not answer it.</p><pre>${esc(item.entry?.command || item.entry?.prompt || JSON.stringify(item.entry))}</pre><p class="policy-note">Session ${esc(item.session_id)} · Expires ${esc(timestamp(item.expires_at*1000))}</p><div class="row-actions"><button class="button" data-hook-id="${esc(item.id)}" data-approve="false">Reject</button><button class="button primary" data-hook-id="${esc(item.id)}" data-approve="true">Allow this hook once</button></div></div>`).join('');
    } catch (failure) { if (failure.status !== 401) confirmationsPanel.dataset.status = 'unavailable'; }
    finally { if (state) confirmationTimer = setTimeout(pollConfirmations,4000); }
  }
  confirmationsPanel?.addEventListener('click',async (event) => {
    const button = event.target.closest('[data-hook-id]');
    if (!button || button.disabled) return;
    const panel = button.closest('.hook-confirmation');
    panel.querySelectorAll('button').forEach((control) => { control.disabled = true; });
    try {
      await api('/api/confirmations/resolve',{id:button.dataset.hookId,approved:button.dataset.approve === 'true'});
      notify(button.dataset.approve === 'true' ? 'This hook was approved once.' : 'Hook rejected.');
      await pollConfirmations();
    } catch (failure) { notify(failure.message,true); panel.querySelectorAll('button').forEach((control) => { control.disabled = false; }); }
  });
  function render() {
    if (!state) return;
    const current = page();
    document.querySelectorAll('[data-page]').forEach((link) => {
      if (link.dataset.page === current) link.setAttribute('aria-current','page');
      else link.removeAttribute('aria-current');
    });
    if (window.innerWidth <= 760) {
      const navigation = $('.navigation');
      const activeLink = navigation?.querySelector('[aria-current=page]');
      if (navigation && activeLink) navigation.scrollLeft = activeLink.offsetLeft - navigation.offsetLeft - (navigation.clientWidth-activeLink.clientWidth)/2;
    }
    $('#breadcrumb-page').textContent = current[0].toUpperCase()+current.slice(1);
    $('#connection-count').textContent = connections().length;
    $('#version').textContent = state.version ? `v${state.version}` : 'Crew Unified';
    document.title = `${current[0].toUpperCase()+current.slice(1)} · Crew Unified`;
    content.innerHTML = ({overview,connections:connectionPage,models,diagnostics,activity})[current]();
    content.setAttribute('aria-busy','false');
  }
  async function refresh() { state = await api('/api/state'); render(); if (page() === 'activity') await loadActivity(); }
  function routeFromForm() {
    const family = form.elements.provider.value;
    if (form.elements.connection_kind.value === 'opencodex') return 'opencodex';
    if (form.elements.connection_kind.value !== 'direct' || !family) return '';
    if (family === 'gemini' && form.elements.auth.value === 'oauth') return 'antigravity-oauth';
    return form.elements.auth.value === 'login' ? `${family}-login` : {codex:'openai-api',claude:'anthropic-api',gemini:'gemini-api'}[family];
  }
  function updateForm() {
    const kind = form.elements.connection_kind.value;
    const proxy = kind === 'opencodex';
    const direct = kind === 'direct';
    const google = form.elements.provider.value === 'gemini';
    const ready = proxy || (direct && Boolean(form.elements.provider.value));
    $('.provider-field').hidden = !direct;
    $('.provider-field').disabled = !direct;
    form.querySelectorAll('input[name="provider"]').forEach((input) => { input.required = direct; });
    $('.auth-field').hidden = !direct || !ready;
    $('.auth-field').disabled = !direct || !ready;
    $('#oauth-method').hidden = !google;
    if (!google && form.elements.auth.value === 'oauth') form.elements.auth.value = 'login';
    const isOAuth = direct && google && form.elements.auth.value === 'oauth';
    const isAPI = direct && ready && form.elements.auth.value === 'api';
    $('#login-heading').textContent = proxy ? 'Use your existing local OpenCodex' : isOAuth ? 'Experimental direct Google OAuth' : 'Use your official CLI login';
    $('#login-copy').textContent = proxy ? 'Configure the proxy URL and local proxy key with cru opencodex configure. Provider logins stay in OpenCodex; no account import or new sign-in is needed. Crew keeps tools and approvals.' : isOAuth ? 'Separate Crew login using a public compatibility registration. Google can refuse service access; consumer subscription support is unverified. No CLI account or API key is reused.' : 'Your account controls model access. Opening sign-in does not verify authentication.';
    $('#api-key-field').hidden = !isAPI;
    $('#login-guidance').hidden = !ready || isAPI;
    for (const id of ['model-id','connection-label']) {
      $('#' + id).closest('.field').hidden = !ready;
      $('#' + id).disabled = !ready;
    }
    $('#save-connection').disabled = !ready;
    $('#model-help').textContent = proxy ? 'Use a qualified provider/model ID from the OpenCodex catalog. Auto and routing aliases are not supported.' : isOAuth ? 'Enter an explicit Gemini ID from the direct OAuth model catalog. Auto and third-party models are not supported.' : isAPI ? 'Enter the exact model ID available to your API account. An explicit model is required.' : 'Use auto for your CLI default, or enter a model available to your account.';
    $('#model-id').placeholder = proxy ? 'e.g. openai/your-model-id' : isOAuth ? 'e.g. gemini-3.8-flash' : isAPI ? 'e.g. a model ID from your provider' : 'auto';
    if (proxy && $('#model-id').value === 'auto') $('#model-id').value = '';
    $('#sign-in').textContent = proxy ? 'Open OpenCodex' : 'Open sign-in terminal';
    $('#api-key').disabled = !isAPI;
    $('#api-key').required = false;
    $('#key-optional').textContent = $('#connection-id').value ? 'leave blank to keep saved key' : 'optional if already configured';
    $('#login-result').hidden = true;
    $('#login-result').replaceChildren();
  }
  function openConnection(id) {
    focusReturn = document.activeElement;
    form.reset();
    $('#connection-id').value = '';
    $('#form-error').hidden = true;
    const item = connections().find((connection) => connection.id === id);
    $('#dialog-title').textContent = item ? 'Edit connection' : 'Add connection';
    if (item) {
      $('#connection-id').value = item.id;
      form.elements.connection_kind.value = item.route === 'opencodex' ? 'opencodex' : 'direct';
      if (item.route !== 'opencodex') form.elements.provider.value = provider(item.route).family;
      form.elements.auth.value = item.route === 'antigravity-oauth' ? 'oauth' : item.route.endsWith('-api') ? 'api' : 'login';
      $('#model-id').value = item.model;
      $('#connection-label').value = item.label || '';
    }
    updateForm();
    dialog.showModal();
    (form.querySelector('input[name="connection_kind"]:checked') || form.querySelector('input[name="connection_kind"]')).focus();
  }
  function closeDialog() { dialog.close(); }
  dialog.addEventListener('close', () => { $('#api-key').value = ''; focusReturn?.focus(); });
  $('#close-dialog').addEventListener('click',closeDialog);
  $('#cancel-dialog').addEventListener('click',closeDialog);
  form.addEventListener('change',(event) => {
    if (event.target.name === 'auth') {
      if (form.elements.auth.value === 'api' && $('#model-id').value === 'auto') $('#model-id').value = '';
      if (form.elements.auth.value === 'login' && !$('#model-id').value) $('#model-id').value = 'auto';
    }
    if (event.target.name === 'connection_kind') $('#model-id').value = '';
    if (event.target.name === 'provider' && !$('#model-id').value && form.elements.auth.value === 'login') $('#model-id').value = 'auto';
    if (['connection_kind','provider','auth'].includes(event.target.name)) { $('#api-key').value = ''; updateForm(); }
  });
  form.addEventListener('submit',async (event) => {
    event.preventDefault();
    if (running) return;
    const route = routeFromForm();
    const model = $('#model-id').value.trim();
    const error = $('#form-error');
    if (!route) { error.textContent = 'Choose a connection method and, for direct connections, a provider.'; error.hidden = false; return; }
    if ((route.endsWith('-api') || ['antigravity-oauth','opencodex'].includes(route)) && model === 'auto') { error.textContent = 'Enter an explicit model ID for this connection.'; error.hidden = false; $('#model-id').focus(); return; }
    let payload = {route,model};
    const label = $('#connection-label').value.trim();
    if (label) payload.label = label;
    if ($('#connection-id').value) payload.id = $('#connection-id').value;
    if (route.endsWith('-api') && $('#api-key').value.trim()) payload.api_key = $('#api-key').value.trim();
    $('#api-key').value = '';
    running = true;
    $('#save-connection').disabled = true;
    $('#save-connection').textContent = 'Saving…';
    error.hidden = true;
    try {
      state = await api('/api/connections',payload);
      preview = null;
      closeDialog();
      render();
      notify('Connection saved locally. Crew settings have not changed.');
    } catch (failure) { error.textContent = failure.message; error.hidden = false; }
    finally { delete payload.api_key; payload = null; running = false; $('#save-connection').disabled = false; $('#save-connection').textContent = 'Save connection'; }
  });
  $('#sign-in').addEventListener('click',async () => {
    const button = $('#sign-in');
    if (button.disabled) return;
    button.disabled = true;
    const target = $('#login-result');
    target.hidden = false;
    target.textContent = 'Preparing official sign-in…';
    try {
      const result = await api('/api/login',{route:routeFromForm()});
      target.innerHTML = `<p>${esc(result.note || (result.opened ? 'Sign-in terminal opened. Complete sign-in there; authentication has not been verified.' : 'Run the official sign-in command in your terminal.'))}</p>${result.command ? `<pre>${esc(result.command)}</pre><button type="button" class="button small" id="copy-login-command">Copy command</button>` : ''}`;
      if (result.command) $('#copy-login-command').addEventListener('click',async () => {
        try { await navigator.clipboard.writeText(result.command); notify('Sign-in command copied.'); }
        catch { notify('Select and copy the command shown above.',true); }
      });
    } catch (failure) { target.textContent = failure.message; }
    finally { button.disabled = false; }
  });
  content.addEventListener('click',async (event) => {
    const button = event.target.closest('[data-action]');
    if (!button || button.disabled || running) return;
    const action = button.dataset.action;
    const id = button.dataset.id;
    if (action === 'reload') { location.reload(); return; }
    if (action === 'add') { openConnection(); return; }
    if (action === 'edit') { openConnection(id); return; }
    if (action === 'test-connection' && !window.confirm('Send one model test request using this connection? This can use your subscription allowance or API credits. No tools or workspace files are sent.')) return;
    if (action === 'delete' && !window.confirm('Delete this saved connection? This does not sign out of the provider or change Crew settings.')) return;
    running = true;
    button.disabled = true;
    const previousText = button.innerHTML;
    button.textContent = action === 'diagnose' ? 'Checking…' : action === 'apply' ? 'Applying…' : 'Working…';
    content.setAttribute('aria-busy','true');
    try {
      if (action === 'opencodex-open') {
        const result = await api('/api/login',{route:'opencodex'});
        notify(result.note || 'Complete provider sign-in in OpenCodex.');
      } else if (action === 'opencodex-models') {
        opencodexCatalog = await api('/api/opencodex/models',{});
        render();
        notify('OpenCodex catalog check finished. No inference was sent.');
      } else if (action === 'antigravity-login') {
        const result = await api('/api/login',{route:'antigravity-oauth'});
        notify(result.note || 'Complete Google sign-in in the opened terminal.');
      } else if (action === 'antigravity-models') {
        antigravityCatalog = await api('/api/antigravity/models',{});
        render();
        notify('Direct catalog check finished. No model inference was sent.');
      } else if (action === 'test-connection') {
        const result = await api('/api/connections/test',{id,confirm:true});
        activityData = null;
        await refresh();
        notify(result.message || (result.status === 'success' ? 'Model test passed.' : 'Model test failed.'),result.status !== 'success');
      } else if (action === 'activity-refresh') {
        await loadActivity();
      } else if (action === 'select' || action === 'delete') {
        state = await api(`/api/connections/${action}`,{id});
        preview = null;
        render();
        notify(action === 'select' ? 'Model selected locally. Preview changes to apply it to Crew.' : 'Connection deleted. Crew settings have not changed.');
      } else if (action === 'diagnose') {
        const result = await api('/api/diagnostics/run',{});
        if (result.connections) state = result;
        else state.diagnostics = result;
        render();
        notify('Local checks finished. Live authentication was not checked.');
      } else if (action === 'preview') {
        preview = await api('/api/crew/preview',{});
        render();
        notify(preview.ready ? 'Preview ready. Review the settings below.' : 'Preview needs attention. Review the setup notes.');
      } else if (action === 'apply') {
        if (!preview?.ready || !preview.preview_id) throw new Error('Create a fresh settings preview before applying.');
        const result = await api('/api/crew/apply',{preview_id:preview.preview_id});
        preview = null;
        await refresh();
        notify(result.note || 'Previewed settings saved to Crew. Running host adoption has not been verified.');
      } else if (action === 'retry') await refresh();
    } catch (failure) { notify(failure.message,true); }
    finally { running = false; content.setAttribute('aria-busy','false'); if (button.isConnected) { button.disabled = false; button.innerHTML = previousText; } }
  });
  window.addEventListener('hashchange',() => { render(); if (state && page() === 'activity') loadActivity(); $('#main').focus({preventScroll:true}); });
  async function start() {
    if (startupAccess) {
      try {
        const session = await api('/api/session', {token:startupAccess});
        if (!session.session_token || !session.csrf_token) throw new Error('The local server did not establish a dashboard session. Reopen the private startup page.');
        sessionToken = session.session_token;
        csrfToken = session.csrf_token || '';
        rememberSession();
        const meta = $('meta[name="crew-unified-csrf"]');
        if (meta) meta.content = csrfToken;
      } finally { startupAccess = null; }
    } else if (sessionToken) {
      const session = await api('/api/session');
      csrfToken = session.csrf_token || '';
      const meta = $('meta[name="crew-unified-csrf"]');
      if (meta) meta.content = csrfToken;
    }
    if (!sessionToken || !csrfToken) { ownerGate(); return; }
    await refresh();
    pollConfirmations();
    if (!sessionStorageAvailable) notify('Browser session storage is unavailable. After a reload, restart the dashboard and open its new private startup page.');
  }
  start().catch((failure) => {
    if (failure.status === 401) {
      ownerGate('The startup link is no longer valid. Run the dashboard command again and open its private startup page.');
    } else {
      content.setAttribute('aria-busy','false');
      content.innerHTML = heading('Workspace unavailable','The local dashboard could not load its configuration.')+`<div class="notice error">${icon('circle')}<div>${esc(failure.message)}</div></div><button class="button" data-action="retry">${icon('refresh')} Try again</button>`;
    }
  });
})();
