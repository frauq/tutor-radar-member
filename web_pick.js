// Разметка веб-клиента меняется. Привязываемся к двум примерам из открытой беседы.
options => new Promise(resolve => {
    const banner = document.createElement('div');
    banner.id = 'radar-picker';
    banner.style.cssText = 'position:fixed;z-index:2147483647;bottom:15px;left:50%;transform:translateX(-50%);' +
        'width:max-content;max-width:90vw;padding:12px 19px;border-radius:16px;background:#302428;' +
        'color:#fff3ec;box-shadow:0 6px 26px #0005;font:15px/1.45 system-ui;pointer-events:none';
    const guides = [
        '1/3 · Нажмите на название открытой группы в шапке',
        '2/3 · Нажмите на текст входящего сообщения',
        '3/3 · Нажмите на текст другого входящего сообщения',
    ];
    const picked = [];
    const address = location.href;
    const show = (hint = '') => {
        banner.textContent = hint + guides[picked.length] + '   ·   Esc — отмена';
    };
    const clean = node => node.innerText.trim().replace(/\s+/g, ' ');
    const parents = node => {
        const nodes = [];
        for (; node && node !== document.body; node = node.parentElement) nodes.push(node);
        return nodes;
    };
    function commonPart(a, b) {
        if (a.localName !== b.localName) return null;
        const tag = a.localName;
        for (const attr of ['data-testid', 'data-test-id', 'data-qa', 'role']) {
            const value = a.getAttribute(attr);
            if (value && value === b.getAttribute(attr) && /^[a-z0-9_-]{1,70}$/i.test(value))
                return tag + '[' + attr + '="' + value + '"]';
        }
        const stable = Array.from(a.classList).filter(name =>
            b.classList.contains(name) && !/(active|selected|hover|focus|unread|first|last)/i.test(name)
        );
        return tag + stable.slice(0, 2).map(name => '.' + CSS.escape(name)).join('');
    }
    function unique(node) {
        let path = '';
        for (const part of parents(node)) {
            let segment = commonPart(part, part);
            if (part.id && /^[a-z][a-z_-]{1,50}$/i.test(part.id)) segment = '#' + CSS.escape(part.id);
            const probe = segment + (path ? ' > ' + path : '');
            if (document.querySelectorAll(probe).length === 1) return probe;
            const siblings = Array.from(part.parentElement.children).filter(el => el.localName === part.localName);
            if (siblings.length > 1) segment += ':nth-of-type(' + (siblings.indexOf(part) + 1) + ')';
            path = segment + (path ? ' > ' + path : '');
        }
        return 'body > ' + path;
    }
    function capture([heading, first, second]) {
        if (![heading, first, second].every(n => n.isConnected) || location.href !== address)
            throw Error('Страница сменилась. Выберите группу заново.');
        const left = parents(first), right = parents(second);
        const ancestor = left.find(el => el.contains(second));
        if (!ancestor || ancestor === first || ancestor === second || ancestor.contains(heading))
            throw Error('Выберите два разных сообщения из одной ленты.');
        // Берём всю ленту, даже если примеры из одной группы сообщений за день.
        let feed = ancestor;
        for (const node of parents(ancestor)) {
            if (node.contains(heading)) break;
            if (node.matches('[role=log],[role=feed],[role=list]') ||
                /(auto|scroll)/.test(getComputedStyle(node).overflowY)) {
                feed = node;
                break;
            }
            if (node.parentElement && !node.parentElement.contains(heading)) feed = node;
        }
        let selector = '';
        for (let i = 0; i < Math.min(left.length, right.length, 7); i++) {
            if (left[i] === ancestor || right[i] === ancestor) break;
            const part = commonPart(left[i], right[i]);
            if (!part) break;
            selector = part + (selector ? ' > ' + selector : '');
            if (part !== left[i].localName || left[i].matches('p,article,li')) break;
        }
        if (!selector) throw Error('Выберите два обычных сообщения с похожим оформлением.');
        const found = Array.from(feed.querySelectorAll(selector));
        if (!found.includes(first) || !found.includes(second) || found.some(n => n.querySelector(selector)))
            throw Error('Не удалось отделить текст сообщений. Попробуйте другие примеры.');
        const name = clean(heading);
        if (!name || name.length > 160) throw Error('Выберите только название группы.');
        return {name, heading: unique(heading), feed: unique(feed), message: selector};
    }
    function stop(result) {
        for (const event of ['pointerdown', 'mousedown', 'click']) window.removeEventListener(event, select, true);
        window.removeEventListener('keydown', escape, true);
        banner.remove();
        resolve(result);
    }
    function escape(event) {
        if (event.key === 'Escape') {
            event.preventDefault();
            event.stopImmediatePropagation();
            stop(null);
        }
    }
    function select(event) {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (event.type !== 'click' || !event.isTrusted) return;
        const node = event.target;
        if (!(node instanceof HTMLElement) || !node.innerText.trim() ||
            node.closest('input,textarea,[contenteditable=true],nav,aside')) {
            show('Нужен текст. ');
            return;
        }
        picked.push(node);
        if (picked.length < 3) return show();
        try {
            stop(capture(picked));
        } catch (error) {
            picked.length = 0;
            show(error.message + ' ');
        }
    }
    if (options?.auto) {
        const visible = node => node instanceof HTMLElement && node.getClientRects().length > 0 &&
            getComputedStyle(node).visibility === 'visible' &&
            !node.closest('nav,aside,form,.ConvoList,.ConvoListItem,[role=navigation],[role=listbox],[hidden],[aria-hidden=true],[contenteditable=true]');
        const all = (root, selector) => Array.from(root.querySelectorAll(selector)).filter(visible);
        const headingQuery = [
            'header h1','header h2','header h3','header [dir=auto]','[role=banner] [dir=auto]',
            '[role=heading]', 'main h2', 'main h3', 'header [class*="title" i]',
            '[class*="header" i] [class*="title" i]', '[class*="header" i] [class*="name" i]',
            '[class*="headerTitle" i]', '[class*="header_title" i]', '[class*="header-title" i]',
            '[data-testid*="header" i][data-testid*="title" i]', '[data-testid*="chat_title" i]'
        ].join(',');
        const headings = all(document, headingQuery).filter(el => clean(el) && clean(el).length <= 160);
        const groupHeader = el => el.closest('header,[role=banner],[class*="header" i]') || el;
        const normalize = value => value.toLowerCase().replace(/ё/g,'е').replace(/[^a-zа-я0-9]+/g,'');
        const matches = el => options.names.some(name => normalize(clean(el)) === normalize(name));
        // MAX использует .text и для имён авторов, и для содержимого цитат.
        // Выбираем только прямой текст входящего пузыря в истории открытой группы.
        const maxHeading = '.openedChat .headerWrapper .title .name .text';
        const maxFeed = '.openedChat .history .scrollListContent--bottom';
        const maxFeeds = maxFeed+', .openedChat .history .windowChatScrollListContent';
        const maxTitles = all(document,maxHeading);
        if (document.querySelector('.openedChat')) {
            const members = all(document,'.openedChat .headerWrapper .subtitle')
                .some(el=>/\d\s*(?:тыс\.?\s*)?участни[кц]|\d\s+из\s+[\d\s]+\s+в сети/i.test(clean(el)));
            if (maxTitles.length !== 1 || !matches(maxTitles[0]) || !members || all(document,maxFeeds).length !== 1) {
                resolve(null);
                return;
            }
            resolve({name:clean(maxTitles[0]),heading:maxHeading,feed:maxFeed,
                message:'.messageWrapper .bordersWrapper[class*="--left"] .bubbleContent > span.text'});
            return;
        }
        const heading = headings.find(matches);
        if (!heading || /подписчик|был[аи]? (сегодня|вчера)|^в сети$/i.test(clean(groupHeader(heading)))) {
            resolve(null);
            return;
        }
        const vkHeading = '.ConvoHeader .ConvoTitle__title';
        const vkFeed = '.ConvoMain .ConvoHistory__flow';
        const vkMessage = '.ConvoHistory__messageBlock .ConvoMessageWithoutBubble__text > .MessageText,' +
            '.ConvoHistory__messageBlock .ConvoMessage__text > .MessageText';
        const vkTitle = all(document,vkHeading);
        const vkHistory = all(document,vkFeed);
        if (vkTitle.length === 1 && matches(vkTitle[0]) && vkHistory.length === 1) {
            resolve({name:clean(vkTitle[0]),heading:vkHeading,feed:vkFeed,message:vkMessage});
            return;
        }
        const feeds = [
            '[role=log]','[role=feed]','[data-testid*="messages" i]',
            '[class*="history" i]', '[class*="messages" i]', '[class*="message-list" i]',
            '[class*="messageList" i]', '[class*="message_list" i]', '[class*="virtual" i]',
            'main','[role=main]'
        ];
        const selectors = [
            '[data-testid*="message_text" i]', '[data-testid*="message-text" i]',
            '[class*="messageText" i]', '[class*="message_text" i]', '[class*="message-text" i]',
            '[class*="im-mess--text" i]', '[data-message-id] [class*="text" i]',
            '[data-mid] [class*="text" i]', '[class*="bubble" i] [class*="text" i]',
            '[class*="message" i] [class*="text" i]', 'article .text', 'article p',
            '[role=log] .text', '[role=log] p', '[role=log] [dir=auto]', '[role=feed] [dir=auto]'
        ];
        const excluded = 'blockquote,[class*="quoted" i],[class*="reply" i],[class*="forward" i],'+
            '[class*="preview" i],[class*="sidebar" i],[class*="chatlist" i],[class*="chat-list" i]';
        for (const region of new Set(feeds.flatMap(s => all(document, s)))) {
            if (region === heading || heading.contains(region) || region.closest(excluded)) continue;
            for (const sel of selectors) {
                const list = all(region, sel).filter(el => !el.closest(excluded) && !el.contains(heading) &&
                    !el.closest('header') && el.innerText.trim()).slice(-8);
                if (!list.length) continue;
                for (let i = list.length - 2; i >= 0; --i) {
                    try {
                        const result = capture([heading, list[i], list.at(-1)]);
                        const feed = document.querySelector(result.feed);
                        if (!feed || feed.querySelector('nav,aside,[role=navigation]')) continue;
                        if (/^(div|span)$/.test(result.message)) continue;
                        result.message = sel;
                        resolve(result);
                        return;
                    } catch (_) { /* Проверяем следующую пару из той же ленты. */ }
                }
                if (list.length === 1 && !region.contains(heading) &&
                    region.matches('[role=log],[role=feed]') && !region.querySelector('nav,aside')) {
                    resolve({name:clean(heading),heading:unique(heading),feed:unique(region),message:sel});
                    return;
                }
            }
        }
        resolve(null);
        return;
    }
    document.documentElement.append(banner);
    for (const event of ['pointerdown', 'mousedown', 'click']) window.addEventListener(event, select, true);
    window.addEventListener('keydown', escape, true);
    show();
})
