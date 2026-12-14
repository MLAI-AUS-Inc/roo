'use strict';
let csrf = '';
let signedIn = false;
const $ = id => document.getElementById(id);
async function api(path, options = {}) {
  const response = await fetch(path, {...options, credentials:'same-origin', headers: {
    'Content-Type':'application/json', ...(csrf ? {'X-Context-CSRF':csrf} : {}), ...(options.headers || {})
  }});
  const data = await response.json();
  if (response.status === 401 || response.status === 403) showIdentity({authenticated:false});
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${response.status})`);
  return data;
}
function status(message) { $('status').textContent = message; }
function clear() { $('upload').reset(); $('replaces').value = ''; }
async function refresh() {
  try {
    const data = await api(signedIn ? '/v1/admin/documents' : '/v1/documents');
    $('library').replaceChildren();
    for (const doc of data.items) {
      const card = document.createElement('article');
      const title = document.createElement('h3'); title.textContent = doc.title || 'Deleted source'; card.append(title);
      const info = document.createElement('p'); info.textContent = `${doc.status || 'published'} · ${doc.updated_at}${doc.error ? ` · ${doc.error}` : ''}`; card.append(info);
      const body = document.createElement('pre'); body.textContent = doc.content || ''; card.append(body);
      function button(label, action) {
        const b = document.createElement('button'); b.textContent = label;
        b.onclick = async () => { b.disabled = true; try { await action(); await refresh(); } catch (e) { status(e.message); } finally { b.disabled = false; } };
        card.append(b);
      }
      if (signedIn && ['draft','failed'].includes(doc.status)) button('Publish publicly', async () => {
        if (confirm('Confirm this entire document is public and suitable for anyone to read?')) await api(`/v1/documents/${doc.id}/publish`, {method:'POST',body:JSON.stringify({confirm_public:true})});
      });
      if (signedIn && doc.status === 'published') button('Replace', () => {
        $('title').value = doc.title; $('content').value = doc.content; $('replaces').value = doc.id; $('editor').scrollIntoView();
      });
      if (signedIn && !['deleted','deleting'].includes(doc.status)) button('Remove', async () => {
        if (confirm('Remove this source from answers immediately and permanently delete its content?')) await api(`/v1/documents/${doc.id}`, {method:'DELETE'});
      });
      $('library').append(card);
    }
    status(data.items.length ? `${data.items.length} sources. Refresh to see ingestion progress.` : 'No published knowledge yet.');
  } catch(e) { status(e.message); }
}
function showIdentity(session) {
  signedIn = session.authenticated === true;
  csrf = signedIn ? session.csrf_token : '';
  $('editor').hidden = !signedIn;
  $('connect').hidden = signedIn;
  $('disconnect').hidden = !signedIn;
  $('identity').textContent = signedIn ? `Signed in as ${session.name}` : 'Sign in with your MLAI administrator account to manage knowledge.';
}
async function loadSession() {
  try { showIdentity(await api('/auth/session')); }
  catch (e) { showIdentity({authenticated:false}); status(e.message); }
  await refresh();
}
$('disconnect').onclick = async () => {
  try { await api('/auth/logout', {method:'POST'}); showIdentity({authenticated:false}); clear(); await refresh(); }
  catch(e) { status(e.message); }
};
$('file').onchange = async () => {
  const file = $('file').files[0]; if (!file) return;
  if (!/\.(txt|md)$/i.test(file.name) || file.size > 96000) { status('Use a text or Markdown file under 96 KB.'); return; }
  const text = await file.text();
  if (text.length > 24000 || text.includes('\u0000')) { status('Use UTF-8 text under 24,000 characters.'); return; }
  $('content').value = text; if (!$('title').value) $('title').value = file.name;
};
$('upload').onsubmit = async event => {
  event.preventDefault();
  const payload = {title:$('title').value,content:$('content').value};
  if ($('replaces').value) payload.replaces = $('replaces').value;
  try { await api('/v1/documents',{method:'POST',headers:{'Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(payload)}); clear(); await refresh(); }
  catch(e) { status(e.message); }
};
$('clear').onclick = clear;
$('refresh').onclick = refresh;
loadSession();
