({rows, invite, openKey}) => {
    const visible = el => el instanceof HTMLElement && el.getClientRects().length &&
        !el.closest('[hidden],[aria-hidden=true]') && getComputedStyle(el).visibility === 'visible';
    const norm = s => (s || '').toLowerCase().replace(/ё/g, 'е').replace(/[^a-zа-я0-9]+/g,'');
    const names = new Map();
    for (const row of rows) for (const title of row.names) {
        const key = norm(title);
        if (key && !names.has(key)) names.set(key, row.key);
    }
    const entries = [];
    const roots = 'aside,nav,[role=navigation],[role=listbox],[data-testid*="convo_list" i],'+
        '[class*="chatList" i],[class*="chat-list" i],[class*="chat_list" i],[class*="dialogList" i],'+
        '[class*="sidebar" i],[class*="convoList" i],[class*="convo_list" i],.scrollListContent--top';
    const labels = '[title],[aria-label],[class*="title" i],[class*="name" i],[dir=auto],strong';
    const joined = new Map();
    const links = Array.from(document.querySelectorAll('a[href]')).filter(visible);
    // В Python передаём только совпадения с каталогом. Остальные диалоги остаются на странице.
    for (const link of links) {
        if (link.closest('article,[role=log],[role=feed],form,[contenteditable=true]')) continue;
        const known = link.closest(roots) || link.matches('[href*="/im/convo/"],[href*="?sel=c"],[href^="/-"]');
        if (!known) continue;
        const values = [link.title,link.getAttribute('aria-label'),link.innerText.split('\n')[0]];
        for (const node of Array.from(link.querySelectorAll(labels)).filter(visible).slice(0,8))
            values.push(node.title, node.innerText);
        for (const value of values) {
            const key = names.get(norm(value));
            if (!key) continue;
            if (joined.has(key) && joined.get(key) !== link.href) joined.set(key,null);
            else joined.set(key,link.href);
            break;
        }
    }
    for (const [key,url] of joined) if (url) entries.push({key,url});
    // В некоторых версиях веб-клиента строки бесед не содержат ссылок.
    const buttons = new Map();
    for (const panel of document.querySelectorAll(roots)) {
        if (!visible(panel)) continue;
        const items = panel.querySelectorAll('[role=option],[role=listitem],[data-chat-id],[data-peer-id],.ConvoListItem__open,.scrollListContent--top button.cell');
        for (const item of items) {
            if (!visible(item) || item.closest('a,form,article,[role=log]') || item.querySelector('a[href]')) continue;
            const title = item.querySelector('h3.title .name .text') ||
                Array.from(item.querySelectorAll(labels)).find(node => visible(node) && names.has(norm(node.innerText)));
            const key = names.get(norm(title?.innerText || item.innerText.split('\n')[0]));
            if (!key || joined.has(key)) continue;
            if (buttons.has(key) && buttons.get(key) !== item) buttons.set(key,null);
            else buttons.set(key,item);
        }
    }
    if (openKey) {
        const item = buttons.get(openKey);
        if (!item) return false;
        item.click();
        return true;
    }
    for (const [key,item] of buttons) if (item) entries.push({key,url:null});
    const matches = el => names.get(norm(el.innerText));
    const heads = '.ConvoHeader .ConvoTitle__title,header h1,header h2,header h3,[role=heading],header [dir=auto],main h2,main h3,'+
        '[class*="header" i] [class*="title" i],[class*="header" i] [class*="name" i],'+
        'header [class*="title" i],[class*="headerTitle" i],[class*="header_title" i],'+
        '[class*="header-title" i],[data-testid*="header" i][data-testid*="title" i]';
    const active = Array.from(document.querySelectorAll(heads)).filter(visible)
        .find(node => !node.closest('nav,aside,[role=navigation],.ConvoList,.ConvoListItem,.scrollListContent--top,.modal,[role=dialog],.history') && matches(node));
    const list = Array.from(document.querySelectorAll(roots)).some(el =>
        visible(el) && el.querySelector('a[href*="/im/"],[role=listitem],[role=option],[data-chat-id],[class*="dialog" i],[class*="chat" i],button.cell h3.title'));
    let state = null, target = null;
    if (invite) {
        const controls = Array.from(document.querySelectorAll('button,[role=button],a')).filter(visible);
        const label = el => (el.innerText || '').trim().replace(/\s+/g,' ');
        const title = document.title + ' ' + Array.from(document.querySelectorAll('h1,h2')).map(label).join(' ');
        const modal = Array.from(document.querySelectorAll('.modal,[role=dialog]')).find(visible);
        const heading = modal?.querySelector('h2.header');
        const actions = modal ? controls.filter(el => modal.contains(el)).map(label) : [];
        const alerts = Array.from(document.querySelectorAll('[role=alert],.toast,[class*="toast" i],.snackbar'))
            .filter(visible).map(label).join(' ');
        if (/проверьте,? что вы не робот|проверяем,? что вы не робот|капча|captcha/i.test(title) ||
            document.querySelector('iframe[src*="captcha"]')) state = 'challenge';
        else if (/недействительн|\b404\b|not found|ссылка устарела|приглашение отозвано/i.test(title+' '+alerts)) state = 'expired';
        else if (/слишком много запросов|слишком часто|превышен лимит/i.test(alerts)) state = 'limited';
        else if (actions.some(a=>/^подписаться/i.test(a)) || /станете подписчиком|будете подписаны на канал/i.test(modal ? label(modal) : '')) state='channel';
        else if (actions.some(a=>/^(отменить|отозвать) заявку/i.test(a)) || /заявка (?:уже )?(отправлена|на рассмотрении)/i.test(alerts)) state='pending';
        else if (heading && actions.includes('Принять') && actions.includes('Отклонить'))
            state = matches(heading) ? 'join' : 'mismatch';
        else if (controls.some(el => /^(вступить|присоединиться|отправить заявку|подать заявку)( |$)/i.test(label(el)))) state = 'join';
        else if (controls.some(el => /^подписаться/i.test(label(el)))) state = 'channel';
        else target = links.find(el => /^(открыть в браузере|в веб-версии|открыть чат|перейти в (чат|беседу))$/i.test(label(el)))?.href;
    }
    return {entries, active: active ? matches(active) : null, ready: Boolean(entries.length || list || active), state, target};
}
