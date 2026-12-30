/* Shared offline shim that makes saved Greenhouse form markup interactive. */
(async () => {
  const form = document.querySelector('#application-form');
  if (!form) return;
  form.noValidate = true;

  let optionsById = window.__GOLDEN_OPTIONS__ || null;
  if (!optionsById) {
    const reply = await fetch('/options.json');
    const meta = await reply.json();
    optionsById = meta.options || {};
  }

  const flat = text => (text || '').replace(/\s+/g, ' ').trim();
  const isLookup = key =>
    /^(candidate-location|(school|degree|discipline)--\d+)$/.test(key);

  // Real Greenhouse hydrates #phone inside an intl-tel-input .iti wrapper.
  const phone = form.querySelector('#phone');
  if (phone && !phone.closest('.iti')) {
    const wrap = document.createElement('div');
    wrap.className = 'iti';
    phone.parentNode.insertBefore(wrap, phone);
    wrap.appendChild(phone);
  }

  const shells = [...form.querySelectorAll('.select-shell')];
  const shellByKey = new Map();

  function setSingleValue(shell, key, option) {
    const container = shell.querySelector('.select__value-container');
    if (!container) return;
    shell.querySelector('.select__placeholder')?.remove();
    shell.querySelector('.select__single-value')?.remove();
    const value = document.createElement('div');
    value.className = 'select__single-value';
    value.textContent = key === 'country' ? option.split(' ').pop() : option;
    container.prepend(value);
  }

  function addMultiValue(shell, option) {
    const container = shell.querySelector('.select__value-container');
    if (!container) return;
    shell.querySelector('.select__placeholder')?.remove();
    const existing = [...shell.querySelectorAll('.select__multi-value__label')].map(
      node => flat(node.textContent)
    );
    if (existing.includes(flat(option))) return;
    const chip = document.createElement('div');
    chip.className = 'select__multi-value';
    const label = document.createElement('div');
    label.className = 'select__multi-value__label';
    label.textContent = option;
    chip.appendChild(label);
    const inputWrap = shell.querySelector('.select__input-container');
    container.insertBefore(chip, inputWrap || null);
  }

  for (const shell of shells) {
    const input = shell.querySelector('input[role="combobox"]');
    if (!input || !input.id) continue;
    const key = input.id;
    shellByKey.set(key, shell);
    const options = optionsById[key] || [];
    const isMulti = !!shell.querySelector('.select__value-container--is-multi');
    const lookup = isLookup(key);

    let menu = shell.querySelector('.menu');
    if (!menu) {
      menu = document.createElement('div');
      menu.className = 'menu';
      shell.appendChild(menu);
    }

    const close = () => {
      menu.replaceChildren();
      input.value = '';
      input.setAttribute('aria-expanded', 'false');
    };

    const open = () => {
      const needle = input.value.toLowerCase();
      const found = options.filter(
        option => !lookup || (needle && option.toLowerCase().includes(needle))
      );
      menu.replaceChildren(
        ...found.map((option, index) => {
          const row = document.createElement('div');
          row.id = `react-select-${key}-option-${index}`;
          row.setAttribute('role', 'option');
          row.textContent = option;
          row.onmousedown = event => event.preventDefault();
          row.onclick = () => {
            if (isMulti) addMultiValue(shell, option);
            else setSingleValue(shell, key, option);
            close();
          };
          return row;
        })
      );
      input.setAttribute('aria-expanded', found.length ? 'true' : 'false');
    };

    input.addEventListener('click', () => {
      if (menu.childElementCount) close();
      else open();
    });
    if (lookup) input.addEventListener('input', open);
    input.addEventListener('keydown', event => {
      if (event.key === 'Escape') close();
    });
    input.addEventListener('blur', close);
  }

  if (phone && shellByKey.has('country')) {
    const countryShell = shellByKey.get('country');
    const countries = optionsById.country || [];
    phone.addEventListener('input', event => {
      const raw = event.target.value.trim();
      if (!raw.startsWith('+')) return;
      const digits = raw.replace(/\D/g, '');
      const match = countries
        .map(opt => ({opt, code: opt.split(' ').pop().replace(/\D/g, '')}))
        .filter(item => item.code && digits.startsWith(item.code))
        .sort((a, b) => b.code.length - a.code.length)[0];
      if (match) setSingleValue(countryShell, 'country', match.opt);
    });
  }

  for (const input of form.querySelectorAll('input[type="file"]')) {
    input.addEventListener('change', async () => {
      if (!input.files || !input.files.length) return;
      const file = input.files[0];
      const group = input.closest('.file-upload');
      if (!group) return;
      const host = group.querySelector('.file-upload__wrapper') || group;
      const progress = document.createElement('div');
      progress.setAttribute('role', 'progressbar');
      host.replaceChildren(progress);
      const reply = await fetch('/upload', {method: 'POST', body: file});
      if (!reply.ok) {
        const err = document.createElement('p');
        err.className = 'helper-text helper-text--error';
        err.textContent = 'Upload failed.';
        host.replaceChildren(err);
        return;
      }
      const done = document.createElement('div');
      done.className = 'file-upload__filename';
      const nameNode = document.createElement('p');
      nameNode.textContent = file.name;
      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      done.append(nameNode, removeBtn);
      host.replaceChildren(done);
    });
  }

  const manualBtn = form.querySelector('[data-testid="cover_letter-text"]');
  if (manualBtn) {
    manualBtn.addEventListener('click', () => {
      const group = manualBtn.closest('.file-upload');
      if (!group || form.querySelector('#cover_letter_text')) return;
      const textarea = document.createElement('textarea');
      textarea.id = 'cover_letter_text';
      group.appendChild(textarea);
    });
  }

  function collectPayload() {
    const payload = {};
    for (const el of form.querySelectorAll('input[id], textarea[id]')) {
      if (el.type === 'file' || el.getAttribute('role') === 'combobox') continue;
      if (el.closest('.file-upload')) continue;
      payload[el.id] = el.type === 'checkbox' ? el.checked : el.value;
    }
    for (const [key, shell] of shellByKey.entries()) {
      const isMulti = !!shell.querySelector('.select__value-container--is-multi');
      if (isMulti) {
        payload[key] = [...shell.querySelectorAll('.select__multi-value__label')].map(
          node => flat(node.textContent)
        );
      } else {
        const single = shell.querySelector('.select__single-value');
        payload[key] = single ? flat(single.textContent) : '';
      }
    }
    for (const group of form.querySelectorAll('.file-upload')) {
      const title = group.querySelector('.upload-label');
      if (!title || !title.id) continue;
      const key = title.id.replace('upload-label-', '');
      const nameNode = group.querySelector('.file-upload__filename p');
      const typed = group.querySelector('textarea');
      payload[key] = nameNode ? flat(nameNode.textContent) : typed ? typed.value : '';
    }
    for (const fs of form.querySelectorAll('fieldset[id]')) {
      const boxes = [...fs.querySelectorAll('input[type="checkbox"][id]')];
      if (!boxes.length) continue;
      payload[fs.id] = boxes
        .filter(box => box.checked)
        .map(box => {
          const lbl = form.querySelector(`label[for="${CSS.escape(box.id)}"]`);
          if (!lbl) return '';
          const copy = lbl.cloneNode(true);
          copy.querySelectorAll('[aria-hidden=true], .required').forEach(x => x.remove());
          return flat(copy.textContent).replace(/[\s*]+$/, '');
        });
    }
    return payload;
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    const reply = await fetch(window.location.pathname, {
      method: 'POST',
      headers: {'content-type': 'application/json'},
      body: JSON.stringify(collectPayload()),
    });
    if (reply.ok) {
      window.location.assign(`${window.location.pathname}/confirmation`);
      return;
    }
    let err = form.querySelector('#submit-error');
    if (!err) {
      err = document.createElement('p');
      err.id = 'submit-error';
      err.className = 'helper-text helper-text--error';
      form.appendChild(err);
    }
    err.textContent = 'There was an error processing your application.';
    err.hidden = false;
    if (button) button.disabled = false;
  });

  // Mark the form hydrated so greenhouse_form._open proceeds.
  form.__reactFixture = true;
})();
