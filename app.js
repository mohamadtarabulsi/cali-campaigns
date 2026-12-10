const field = id => document.getElementById(id);
let token;

async function api(path, data) {
  const options = data ? {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Campaign-Session': token},
    body: JSON.stringify(data),
  } : {};
  const response = await fetch(path, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error);
  return value;
}

function payload() {
  return Object.fromEntries(['name', 'message', 'recipients', 'rate'].map(id => [id, field(id).value]));
}

function showPreview(result) {
  field('result').replaceChildren();
  const rows = [
    ['Encoding', result.sms.encoding],
    ['Segments per message', result.sms.segments],
    ['Total segments', result.total_segments],
    ['Estimated cost', '$' + result.estimated_cost],
  ];
  for (const [label, value] of rows) {
    const term = document.createElement('dt');
    const detail = document.createElement('dd');
    term.textContent = label;
    detail.textContent = value;
    field('result').append(term, detail);
  }
}

async function showDrafts() {
  const drafts = await api('/api/drafts');
  field('drafts').replaceChildren();
  for (const {name, data} of drafts) {
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = name;
    button.addEventListener('click', () => {
      field('name').value = name;
      for (const [id, value] of Object.entries(data)) field(id).value = value;
      run(false);
    });
    item.append(button);
    field('drafts').append(item);
  }
}

async function run(save) {
  const data = payload();
  field('bubble').textContent = data.message;
  field('result').replaceChildren();
  try {
    showPreview(await api(save ? '/api/drafts' : '/api/preview', data));
    field('status').textContent = save ? 'Draft saved.' : '';
    if (save) await showDrafts();
  } catch (error) {
    field('status').textContent = error.message;
  }
}

async function init() {
  token = (await api('/api/session')).token;
  field('campaign').addEventListener('submit', event => { event.preventDefault(); run(false); });
  field('save').addEventListener('click', () => {
    if (field('campaign').reportValidity()) run(true);
  });
  field('message').addEventListener('input', () => { field('bubble').textContent = field('message').value; });
  await showDrafts();
  await run(false);
}

init().catch(error => { field('status').textContent = error.message; });
